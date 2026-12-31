# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio centralizado de importación."""

import hashlib
import threading
from typing import Dict, Type, List, Any
from flask import current_app
from sqlalchemy import case, event, func, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from cacao_accounting.database import database
from cacao_accounting.default_scope import lock_default_scope
from cacao_accounting.imports.column_labels import canonical_columns
from cacao_accounting.imports.csv_dialect import ImportCSVFormatError
from cacao_accounting.imports.models import ImportBatch, ImportBatchDocumentCheckpoint, ImportBatchError
from cacao_accounting.imports.readers.csv_reader import CSVReader
from cacao_accounting.imports.readers.limits import ImportReadLimitError
from cacao_accounting.imports.readers.ods_reader import ODSReader
from cacao_accounting.imports.adapters.journal_entry import JournalEntryAdapter
from cacao_accounting.imports.adapters.customer import CustomerAdapter
from cacao_accounting.imports.adapters.vendor import VendorAdapter
from cacao_accounting.imports.adapters.chart_of_accounts import ChartOfAccountsAdapter
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.imports.adapters.cash_forecast_entry import CashForecastEntryAdapter
from cacao_accounting.imports.adapters.transaction_documents import (
    DeliveryNoteAdapter,
    PurchaseInvoiceAdapter,
    PurchaseOrderAdapter,
    PurchaseQuotationAdapter,
    PurchaseReceiptAdapter,
    PurchaseRequestAdapter,
    SalesInvoiceAdapter,
    SalesOrderAdapter,
    SalesQuotationAdapter,
    SalesRequestAdapter,
    SupplierQuotationAdapter,
)
from cacao_accounting.imports.utils.validation import is_period_open
from cacao_accounting.cache import invalidate_cache
from cacao_accounting.i18n import _
from datetime import datetime

from cacao_accounting.database.utc import utcnow

EL_ARCHIVO_NO_CONTIENE_FILAS_DE_DATOS = "El archivo no contiene filas de datos."


# Las columnas de importación son instantes UTC (UTCDateTime, #2599): el
# reloj de aplicación entrega valores aware y no se mezcla naive/aware.
def _utc_now() -> datetime:
    """Devuelve el instante UTC actual con zona explícita."""
    return utcnow()


def _source_fingerprint(path: str | None) -> str:
    """Devuelve una huella estable del archivo fuente para identidad de importación."""
    if not path:
        return ""
    try:
        with open(path, "rb") as source:
            return hashlib.sha256(source.read()).hexdigest()
    except OSError:
        return ""


IMPORT_SYNC_MAX_ROWS = 100
REVALIDATABLE_IMPORT_STATUSES = {1, 2, 3, 7}
UPLOADABLE_IMPORT_STATUSES = {0, *REVALIDATABLE_IMPORT_STATUSES}
STRUCTURAL_ERROR_TYPES = {
    "DUPLICATE_COLUMN",
    "UNKNOWN_COLUMN",
    "PROHIBITED_COLUMN",
    "MISSING_COLUMN",
    "MISSING_HEADER",
    "EXTRA_CELLS",
}
_IMPORT_BATCH_SESSION_KEY = "import_batch_worker_id"
_IMPORT_DOCUMENT_CHECKPOINT_KEY = "import_batch_document_checkpoint"
_IMPORT_DOCUMENT_CHECKPOINT_WRITTEN_KEY = "import_batch_document_checkpoint_written"


class ImportBatchOwnershipLost(RuntimeError):
    """Raised when recovery or cancellation has taken ownership from a worker."""


@event.listens_for(Session, "before_commit")
def _renew_import_batch_lease(session: Session) -> None:
    """Renew and fence an import worker before every internal service commit."""
    batch_id = session.info.get(_IMPORT_BATCH_SESSION_KEY)
    if not batch_id:
        return
    result = session.connection().execute(
        update(ImportBatch).where(ImportBatch.id == batch_id, ImportBatch.import_status == 4).values(started_at=_utc_now())
    )
    if (getattr(result, "rowcount", 0) or 0) != 1:
        raise ImportBatchOwnershipLost(f"Import batch {batch_id} is no longer owned by this worker.")
    checkpoint_data = session.info.get(_IMPORT_DOCUMENT_CHECKPOINT_KEY)
    if checkpoint_data and not session.info.get(_IMPORT_DOCUMENT_CHECKPOINT_WRITTEN_KEY):
        session.add(ImportBatchDocumentCheckpoint(**checkpoint_data))
        session.info[_IMPORT_DOCUMENT_CHECKPOINT_WRITTEN_KEY] = True


@event.listens_for(Session, "after_rollback")
def _reset_import_document_checkpoint(session: Session) -> None:
    """Allow a rolled-back document transaction to retry checkpoint insertion."""
    if _IMPORT_DOCUMENT_CHECKPOINT_KEY in session.info:
        session.info[_IMPORT_DOCUMENT_CHECKPOINT_WRITTEN_KEY] = False


class _IndexedImportRow(dict[str, Any]):
    """Conserva el número de fila fuente sin exponer metadatos al adaptador."""

    def __init__(self, values: Dict[str, Any], row_number: int) -> None:
        super().__init__(values)
        self.row_number = row_number


class ImportService:
    """Servicio principal para gestionar importaciones."""

    ADAPTERS: Dict[str, Type] = {
        "journal_entry": JournalEntryAdapter,
        "customer": CustomerAdapter,
        "vendor": VendorAdapter,
        "chart_of_accounts": ChartOfAccountsAdapter,
        "bank_statement": BankStatementAdapter,
        "cash_forecast_entry": CashForecastEntryAdapter,
        "purchase_request": PurchaseRequestAdapter,
        "purchase_quotation": PurchaseQuotationAdapter,
        "supplier_quotation": SupplierQuotationAdapter,
        "purchase_order": PurchaseOrderAdapter,
        "purchase_receipt": PurchaseReceiptAdapter,
        "purchase_invoice": PurchaseInvoiceAdapter,
        "sales_request": SalesRequestAdapter,
        "sales_quotation": SalesQuotationAdapter,
        "sales_order": SalesOrderAdapter,
        "delivery_note": DeliveryNoteAdapter,
        "sales_invoice": SalesInvoiceAdapter,
    }

    FORBIDDEN_COLUMNS = [
        "company_id",
        "empresa",
        "compañía",
        "record_type",
        "tipo_registro",
        "sequence_id",
        "serie",
        "secuencia",
        "accounting_book_id",
        "libro_contable",
    ]

    def _get_reader(self, format: str):
        """Carga los lectores de Excel solo para el formato solicitado."""
        match format.lower():
            case "csv":
                return CSVReader()
            case "ods":
                return ODSReader()
            case "xls":
                from cacao_accounting.imports.readers.xls_reader import XLSReader

                return XLSReader()
            case "xlsx":
                from cacao_accounting.imports.readers.xlsx_reader import XLSXReader

                return XLSXReader()
            case _:
                raise ValueError(_("Formato no soportado: %(format)s") % {"format": format})

    def _get_adapter(self, record_type: str):
        adapter_class = self.ADAPTERS.get(record_type)
        if not adapter_class:
            raise ValueError(_("Tipo de registro no soportado: %(record_type)s") % {"record_type": record_type})
        return adapter_class()

    def _normalize_rows(self, columns: List[str], rows: List[List[Any]]) -> List[Dict[str, Any]]:
        """Convierte filas de lista a diccionarios usando los nombres de columna."""
        return [
            {column: row[index] if index < len(row) else "" for index, column in enumerate(columns) if column} for row in rows
        ]

    def _canonicalize_table_headers(self, table: Any, adapter: Any) -> None:
        """Map localized template headers to the adapter's canonical names."""
        expected_columns = getattr(adapter, "columns", None)
        if expected_columns is not None:
            table.columns = canonical_columns(table.columns, expected_columns, getattr(adapter, "column_aliases", {}))

    def validate(self, batch_id: str) -> bool:
        """Valida estructuralmente y por reglas de negocio un lote de importación."""
        if not self._claim_batch(batch_id, REVALIDATABLE_IMPORT_STATUSES):
            return False
        batch = database.session.get(ImportBatch, batch_id)
        if not batch:
            return False

        try:
            self._retire_current_errors(batch_id)
            if not self._validate_accounting_book_rule(batch):
                return True

            reader = self._get_reader(batch.source_format)
            adapter = self._get_adapter(batch.record_type)
            table = reader.read(batch.source_path)
            self._canonicalize_table_headers(table, adapter)

            structural_errors = self._collect_structural_errors(batch_id, table, adapter)
            if structural_errors:
                self._commit_structural_errors(batch, batch_id, structural_errors)
                return True
            if not table.rows:
                self._commit_empty_file_error(batch, batch_id)
                return True

            normalized_rows = self._normalize_rows(table.columns, table.rows)
            docs = self._group_by_reference(table.columns, normalized_rows, adapter)
            checkpoints = self._checkpoints_for_source(batch, docs)
            docs = {ref: rows for ref, rows in docs.items() if ref not in checkpoints}
            batch.total_rows = len(normalized_rows)
            batch.success_rows = sum(checkpoint.row_count for checkpoint in checkpoints.values())
            batch.processed_rows = batch.success_rows
            batch.error_rows = 0

            business_errors_count = self._collect_business_errors(adapter, batch_id, batch.company_id, docs)
            batch.import_status = 2 if business_errors_count > 0 else 3
            batch.started_at = None
            database.session.commit()

        except Exception as e:
            # Cualquier falla del lector o del adaptador es un lote inválido:
            # estado 7 con el error registrado. Un archivo corrupto que pasa
            # el chequeo MIME (zip truncado, hoja no soportada) no debe dejar
            # el lote atrapado en 'procesando'.
            database.session.rollback()
            self._handle_validation_error(batch, batch_id, e)
        return True

    def _validate_accounting_book_rule(self, batch: ImportBatch) -> bool:
        """Valida regla de libro contable solo para journal_entry."""
        if batch.record_type != "journal_entry" and batch.accounting_book_id:
            database.session.add(
                ImportBatchError(
                    batch_id=batch.id,
                    field_name="accounting_book_id",
                    error_type="BUSINESS_RULE",
                    message="El libro contable solo se permite para comprobantes contables.",
                )
            )
            batch.import_status = 7
            batch.started_at = None
            database.session.commit()
            return False
        return True

    def replace_source(self, batch_id: str, *, filename: str, source_format: str, source_path: str) -> bool:
        """Reemplaza el archivo solo si el lote sigue siendo recuperable."""
        lock_default_scope("import_batch", batch_id)
        batch = database.session.execute(
            database.select(ImportBatch)
            .where(ImportBatch.id == batch_id)
            .with_for_update(of=ImportBatch)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        has_checkpoints = bool(self._load_checkpoints(batch_id))
        if (
            batch is None
            or batch.import_status not in UPLOADABLE_IMPORT_STATUSES
            or batch.success_rows
            or batch.processed_rows
            or has_checkpoints
        ):
            database.session.rollback()
            return False
        batch.source_filename = filename
        batch.source_format = source_format
        batch.source_path = source_path
        batch.import_status = 1
        batch.started_at = None
        batch.completed_at = None
        batch.success_rows = 0
        batch.error_rows = 0
        batch.warning_rows = 0
        batch.processed_rows = 0
        batch.total_rows = 0
        batch.cancel_requested = False
        self._retire_current_errors(batch.id)
        database.session.commit()
        return True

    def _claim_batch(self, batch_id: str, allowed_statuses: set[int]) -> bool:
        """Toma un lote mediante una transición condicional segura entre motores."""
        lock_default_scope("import_batch", batch_id)
        has_checkpoints = (
            database.select(ImportBatchDocumentCheckpoint.id)
            .where(ImportBatchDocumentCheckpoint.batch_id == ImportBatch.id)
            .exists()
        )
        result = database.session.execute(
            update(ImportBatch)
            .where(
                ImportBatch.id == batch_id,
                ImportBatch.import_status.in_(allowed_statuses),
                database.or_(
                    database.and_(ImportBatch.success_rows == 0, ImportBatch.processed_rows == 0),
                    has_checkpoints,
                ),
            )
            .values(import_status=4, started_at=_utc_now())
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            database.session.rollback()
            return False
        database.session.commit()
        return True

    @staticmethod
    def _retire_current_errors(batch_id: str) -> None:
        """Keep prior error evidence while marking it as belonging to an older attempt."""
        database.session.execute(
            update(ImportBatchError)
            .where(ImportBatchError.batch_id == batch_id, ImportBatchError.is_current.is_(True))
            .values(is_current=False)
            .execution_options(synchronize_session=False)
        )

    @staticmethod
    def _load_checkpoints(batch_id: str) -> dict[str, ImportBatchDocumentCheckpoint]:
        """Load the confirmed document checkpoints for a batch."""
        rows = database.session.execute(database.select(ImportBatchDocumentCheckpoint).filter_by(batch_id=batch_id)).scalars()
        return {row.document_ref: row for row in rows}

    def _checkpoints_for_source(
        self, batch: ImportBatch, documents: dict[str, list]
    ) -> dict[str, ImportBatchDocumentCheckpoint]:
        """Require a resumed batch to retain its original file and document set."""
        checkpoints = self._load_checkpoints(batch.id)
        if not checkpoints:
            return checkpoints
        fingerprint = _source_fingerprint(batch.source_path)
        for reference, checkpoint in checkpoints.items():
            if checkpoint.source_fingerprint != fingerprint or reference not in documents:
                raise ValueError(
                    _(
                        "El archivo o los documentos cambiaron después de confirmar parte del lote. "
                        "Conserve este lote y cree otro solo con los documentos pendientes."
                    )
                )
        return checkpoints

    def progress_summary(self, batch_id: str) -> tuple[bool, int]:
        """Return whether a batch has committed documents and their source row count."""
        result = database.session.execute(
            database.select(
                func.count(ImportBatchDocumentCheckpoint.id),
                func.coalesce(func.sum(ImportBatchDocumentCheckpoint.row_count), 0),
            ).where(ImportBatchDocumentCheckpoint.batch_id == batch_id)
        ).one()
        return bool(result[0]), int(result[1] or 0)

    def _collect_structural_errors(self, batch_id: str, table: Any, adapter: Any) -> List[ImportBatchError]:
        """Recolecta errores estructurales de encabezados y filas."""
        errors = self._collect_header_errors(batch_id, table.columns, adapter)
        errors.extend(self._collect_row_width_errors(batch_id, table.columns, table.rows))
        return errors

    def _collect_header_errors(self, batch_id: str, columns: List[str], adapter: Any) -> List[ImportBatchError]:
        """Valida encabezados duplicados, desconocidos, prohibidos y requeridos."""
        errors = []
        available_columns = set(columns)
        seen_columns = set()
        expected_columns = set(getattr(adapter, "columns", []))
        for col in columns:
            if not col:
                continue
            if col in seen_columns:
                errors.append(
                    ImportBatchError(
                        batch_id=batch_id,
                        field_name=col,
                        error_type="DUPLICATE_COLUMN",
                        message=_("La columna %(column)s aparece más de una vez después de normalizar los encabezados.")
                        % {"column": col},
                    )
                )
            seen_columns.add(col)
            if expected_columns and col not in expected_columns:
                errors.append(
                    ImportBatchError(
                        batch_id=batch_id,
                        field_name=col,
                        error_type="UNKNOWN_COLUMN",
                        message=_("La columna %(column)s no pertenece al formato de importación.") % {"column": col},
                    )
                )
            if col.lower() in self.FORBIDDEN_COLUMNS:
                errors.append(
                    ImportBatchError(
                        batch_id=batch_id,
                        field_name=col,
                        error_type="PROHIBITED_COLUMN",
                        message=f"Columna prohibida detectada: {col}",
                    )
                )

        for req_col in adapter.required_columns:
            if req_col not in available_columns:
                errors.append(
                    ImportBatchError(
                        batch_id=batch_id,
                        field_name=req_col,
                        error_type="MISSING_COLUMN",
                        message=f"Columna requerida faltante: {req_col}",
                    )
                )
        return errors

    def _collect_row_width_errors(self, batch_id: str, columns: List[str], rows: List[List[Any]]) -> List[ImportBatchError]:
        """Detecta contenido bajo encabezados vacíos o fuera de la tabla."""
        errors = []
        for row_number, row in enumerate(rows, start=1):
            for index, value in enumerate(row[: len(columns)]):
                if not columns[index] and self._has_cell_value(value):
                    errors.append(
                        ImportBatchError(
                            batch_id=batch_id,
                            row_number=row_number,
                            error_type="MISSING_HEADER",
                            message=_("La columna tiene datos pero no tiene encabezado."),
                        )
                    )
                    break
            if any(self._has_cell_value(value) for value in row[len(columns) :]):
                errors.append(
                    ImportBatchError(
                        batch_id=batch_id,
                        row_number=row_number,
                        error_type="EXTRA_CELLS",
                        message=_("La fila contiene datos después de la última columna con encabezado."),
                    )
                )
        return errors

    @staticmethod
    def _has_cell_value(value: Any) -> bool:
        """Determina si una celda contiene contenido significativo."""
        return value is not None and (not isinstance(value, str) or bool(value.strip()))

    def _commit_structural_errors(self, batch: ImportBatch, batch_id: str, errors: List[ImportBatchError]) -> None:
        """Persistir errores estructurales y marca batch como fallido."""
        del batch_id
        for err in errors:
            database.session.add(err)
        batch.import_status = 7
        batch.started_at = None
        database.session.commit()

    def _collect_business_errors(self, adapter: Any, batch_id: str, company_id: str, docs: Dict[str, List]) -> int:
        """Recolecta errores de negocio de filas y documentos."""
        errors_count = 0
        batch = database.session.get(ImportBatch, batch_id)
        context = {"company_id": company_id, "accounting_book_id": batch.accounting_book_id if batch else None}
        for ref, rows in docs.items():
            for i, row in enumerate(rows, start=1):
                for err_msg in adapter.validate_row(row):
                    errors_count += 1
                    database.session.add(
                        ImportBatchError(
                            batch_id=batch_id,
                            row_number=getattr(row, "row_number", i),
                            document_ref=ref,
                            error_type="ROW_VALIDATION",
                            message=err_msg,
                        )
                    )

            for err_msg in adapter.validate_document(rows, context):
                errors_count += 1
                database.session.add(
                    ImportBatchError(batch_id=batch_id, document_ref=ref, error_type="BUSINESS_RULE", message=err_msg)
                )
        batch_validator = getattr(adapter, "validate_batch_documents", None)
        if callable(batch_validator):
            for err_msg in batch_validator(docs, context):
                errors_count += 1
                database.session.add(ImportBatchError(batch_id=batch_id, error_type="BUSINESS_RULE", message=err_msg))
        return errors_count

    def _commit_empty_file_error(self, batch: ImportBatch, batch_id: str) -> None:
        """Marca un archivo con encabezados pero sin filas como inválido (#1065)."""
        database.session.add(
            ImportBatchError(
                batch_id=batch_id,
                error_type="NO_DATA_ROWS",
                message=_(EL_ARCHIVO_NO_CONTIENE_FILAS_DE_DATOS),
            )
        )
        batch.import_status = 7
        batch.started_at = None
        database.session.commit()

    def _handle_validation_error(self, batch: ImportBatch, batch_id: str, e: Exception) -> None:
        """Registra fallos de validación y evita dejar el lote procesando."""
        error_type = "RESOURCE_LIMIT" if isinstance(e, ImportReadLimitError) else "SYSTEM_ERROR"
        self._retire_current_errors(batch_id)
        database.session.add(ImportBatchError(batch_id=batch_id, error_type=error_type, message=str(e)))
        batch.import_status = 7
        batch.started_at = None
        database.session.commit()

    def preview(self, batch_id: str) -> Dict[str, Any]:
        """Obtiene información para la vista previa del lote."""
        batch = database.session.get(ImportBatch, batch_id)
        if not batch:
            return {}

        reader = self._get_reader(batch.source_format)
        adapter = self._get_adapter(batch.record_type)
        persisted_errors = ImportBatchError.query.filter_by(batch_id=batch_id, is_current=True).all()
        try:
            table = reader.read(batch.source_path)
        except Exception as exc:  # pylint: disable=broad-exception-caught  # Readers raise format-specific exceptions.
            return self._reader_preview_error(batch, persisted_errors, exc)
        self._canonicalize_table_headers(table, adapter)
        structural_errors = self._collect_structural_errors(batch_id, table, adapter)
        errors = [error for error in persisted_errors if error.error_type not in STRUCTURAL_ERROR_TYPES]
        errors.extend(structural_errors)
        if structural_errors:
            docs = {}
        else:
            normalized_rows = self._normalize_rows(table.columns, table.rows)
            docs = self._group_by_reference(table.columns, normalized_rows, adapter)

        sample_rows_list = table.rows[:10]

        return {
            "batch": batch,
            "columns": table.columns,
            "sample_rows": sample_rows_list,
            "total_documents": len(docs),
            "errors": errors,
        }

    @staticmethod
    def _reader_preview_error(
        batch: ImportBatch, persisted_errors: list[ImportBatchError], error: Exception
    ) -> Dict[str, Any]:
        """Devuelve el detalle del lote cuando el lector no puede abrir la fuente."""
        is_resource_limit = isinstance(error, ImportReadLimitError)
        is_bad_csv = isinstance(error, ImportCSVFormatError)
        error_type = "RESOURCE_LIMIT" if is_resource_limit else "SYSTEM_ERROR"
        message = str(error) if is_resource_limit or is_bad_csv else _("No se pudo leer el archivo de importación.")
        errors = [
            item
            for item in persisted_errors
            if item.error_type not in STRUCTURAL_ERROR_TYPES | {"RESOURCE_LIMIT", "SYSTEM_ERROR"}
        ]
        errors.append(ImportBatchError(batch_id=batch.id, error_type=error_type, message=message))
        return {"batch": batch, "columns": [], "sample_rows": [], "total_documents": 0, "errors": errors}

    def execute(self, batch_id: str) -> bool:
        """Ejecuta la importación del lote de forma síncrona o asíncrona."""
        batch = database.session.get(ImportBatch, batch_id)
        if not batch:
            return False

        has_checkpoints = bool(self._load_checkpoints(batch_id))
        if (
            batch.import_status != 3
            or batch.started_at
            or ((batch.success_rows or batch.processed_rows) and not has_checkpoints)
        ):
            return False

        if not self._claim_batch(batch_id, {3}):
            return False

        try:
            reader = self._get_reader(batch.source_format)
            table = reader.read(batch.source_path)
        except Exception as exc:
            self._handle_execution_error(batch_id, exc)
            return True
        if not table.rows:
            self._handle_execution_error(batch_id, ValueError(_(EL_ARCHIVO_NO_CONTIENE_FILAS_DE_DATOS)))
            return True

        if len(table.rows) > IMPORT_SYNC_MAX_ROWS:
            thread = threading.Thread(
                target=self._execute_task,
                args=(current_app._get_current_object(), batch_id),  # type: ignore[attr-defined]
                daemon=True,
            )
            thread.start()
        else:
            self._execute_task(current_app._get_current_object(), batch_id)  # type: ignore[attr-defined]
            database.session.expire_all()
        return True

    def cancel(self, batch_id: str) -> bool:
        """Solicita cancelación solo mientras el worker conserva el lote."""
        result = database.session.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch_id, ImportBatch.import_status == 4)
            .values(cancel_requested=True)
            .execution_options(synchronize_session=False)
        )
        database.session.commit()
        return (getattr(result, "rowcount", 0) or 0) == 1

    def _process_document(
        self,
        adapter: Any,
        ref: str,
        rows: list,
        context: dict,
        batch: Any,
        batch_id: str,
    ) -> tuple[int, int] | None:
        """Procesa un documento individual dentro de la importación."""
        session = database.session()
        previous_batch_id = session.info.get(_IMPORT_BATCH_SESSION_KEY)
        session.info[_IMPORT_BATCH_SESSION_KEY] = batch_id
        try:
            if not self._renew_batch_claim(batch_id):
                database.session.rollback()
                self._check_batch_cancellation(batch, batch_id)
                return None

            fingerprint = str(context.get("import_fingerprint") or "")
            if not fingerprint:
                raise ValueError(_("No se pudo verificar el archivo fuente para guardar el progreso del lote."))
            doc_obj = adapter.build_document(rows, context)
            self._validate_document_period(doc_obj, batch)
            session.info[_IMPORT_DOCUMENT_CHECKPOINT_KEY] = {
                "batch_id": batch_id,
                "document_ref": ref,
                "source_fingerprint": fingerprint,
                "row_count": len(rows),
            }
            session.info[_IMPORT_DOCUMENT_CHECKPOINT_WRITTEN_KEY] = False
            adapter.persist_document(doc_obj)
            database.session.commit()
            # Los adaptadores de terceros crean Party/CompanyParty: el selector de
            # datos maestros debe dejar de servir la lista anterior (#1900).
            invalidate_cache("smart-select-master-data")
            return len(rows), 0
        finally:
            session.info.pop(_IMPORT_DOCUMENT_CHECKPOINT_KEY, None)
            session.info.pop(_IMPORT_DOCUMENT_CHECKPOINT_WRITTEN_KEY, None)
            if previous_batch_id is None:
                session.info.pop(_IMPORT_BATCH_SESSION_KEY, None)
            else:
                session.info[_IMPORT_BATCH_SESSION_KEY] = previous_batch_id

    @staticmethod
    def _renew_batch_claim(batch_id: str) -> bool:
        """Renueva la marca del worker dentro de la transaccion del documento.

        El UPDATE condicional adquiere el lock de la fila hasta confirmar el
        documento y evita que recovery clasifique como vencido un worker activo.
        """
        result = database.session.execute(
            update(ImportBatch)
            .where(
                ImportBatch.id == batch_id,
                ImportBatch.import_status == 4,
                ImportBatch.cancel_requested.is_(False),
            )
            .values(started_at=_utc_now())
            .execution_options(synchronize_session=False)
        )
        return (getattr(result, "rowcount", 0) or 0) == 1

    def _validate_document_period(self, doc_obj: Any, batch: Any) -> None:
        """Valida que el periodo contable esté abierto para el documento."""
        raw_dates = self._extract_document_date(doc_obj)
        dates = raw_dates if isinstance(raw_dates, list) else [raw_dates]
        for raw_date in dates:
            if raw_date in (None, ""):
                continue
            doc_date = self._parse_document_date(raw_date)
            if doc_date is None:
                raise ValueError(_("Fecha de documento inválida: %(date)s") % {"date": raw_date})
            if not is_period_open(batch.company_id, doc_date):
                raise ValueError(_("El periodo contable para la fecha %(date)s está cerrado.") % {"date": doc_date})

    def _extract_document_date(self, doc_obj: Any) -> Any:
        """Extrae la fecha de publicación del documento."""
        if isinstance(doc_obj, list):
            return [self._extract_document_date(item) for item in doc_obj]
        if isinstance(doc_obj, dict):
            return doc_obj.get("posting_date")
        if hasattr(doc_obj, "posting_date"):
            return doc_obj.posting_date
        return None

    def _parse_document_date(self, doc_date: Any) -> Any:
        """Convierte fecha en string ISO a objeto date."""
        if isinstance(doc_date, str):
            try:
                return datetime.strptime(doc_date, "%Y-%m-%d").date()
            except ValueError:
                return None
        return doc_date

    def _execute_task(self, app, batch_id: str):
        """Tarea de fondo para procesar la importación."""
        with app.app_context():
            claimed = database.session.execute(
                update(ImportBatch)
                .where(
                    ImportBatch.id == batch_id,
                    ImportBatch.import_status == 4,
                    ImportBatch.cancel_requested.is_(False),
                )
                .values(started_at=_utc_now())
                .execution_options(synchronize_session=False)
            )
            if (getattr(claimed, "rowcount", 0) or 0) != 1:
                database.session.rollback()
                return
            database.session.commit()
            database.session.expire_all()
            batch = database.session.get(ImportBatch, batch_id)
            if not batch:
                return

            try:
                reader = self._get_reader(batch.source_format)
                adapter = self._get_adapter(batch.record_type)
                table = reader.read(batch.source_path)
                self._canonicalize_table_headers(table, adapter)
                if self._check_batch_cancellation(batch, batch_id):
                    return
                # El archivo puede cambiar entre la validación de `execute()` y
                # esta segunda lectura del worker. Nunca se anuncia éxito para
                # cero datos (#1200).
                if not table.rows:
                    self._handle_execution_error(batch_id, ValueError(_(EL_ARCHIVO_NO_CONTIENE_FILAS_DE_DATOS)))
                    return
                structural_errors = self._collect_structural_errors(batch_id, table, adapter)
                if structural_errors:
                    self._commit_execution_structural_errors(batch_id, structural_errors)
                    return

                normalized_rows = self._normalize_rows(table.columns, table.rows)
                docs = self._group_by_reference(table.columns, normalized_rows, adapter)
                checkpoints = self._checkpoints_for_source(batch, docs)
                docs = {ref: rows for ref, rows in docs.items() if ref not in checkpoints}
                self._retire_current_errors(batch_id)
                batch.total_rows = len(normalized_rows)
                batch.success_rows = sum(checkpoint.row_count for checkpoint in checkpoints.values())
                batch.processed_rows = batch.success_rows
                batch.error_rows = 0
                business_errors_count = self._collect_business_errors(adapter, batch_id, batch.company_id, docs)
                if business_errors_count:
                    self._transition_execution_status(batch_id, 2)
                    database.session.commit()
                    return

                order_documents = getattr(adapter, "order_documents", None)
                if callable(order_documents):
                    docs = order_documents(docs)

                context = {
                    "company_id": batch.company_id,
                    "sequence_id": batch.sequence_id,
                    "accounting_book_id": batch.accounting_book_id,
                    "record_type": batch.record_type,
                    "created_by": batch.created_by,
                    "import_batch_id": batch.id,
                    "import_fingerprint": _source_fingerprint(batch.source_path),
                }

                success_count, error_count = self._process_all_documents(batch, batch_id, adapter, docs, context)
                self._finalize_execution(batch, batch_id, success_count, error_count)

            except Exception as e:
                self._handle_execution_error(batch_id, e)

    def _process_all_documents(
        self, batch: Any, batch_id: str, adapter: Any, docs: Dict[str, List], context: dict
    ) -> tuple[int, int]:
        """Procesa todos los documentos del lote."""
        checkpoints = self._load_checkpoints(batch_id)
        success_count = sum(checkpoint.row_count for checkpoint in checkpoints.values())
        error_count = 0

        for ref, rows in docs.items():
            if ref in checkpoints:
                continue
            if self._check_batch_cancellation(batch, batch_id):
                return success_count, error_count

            try:
                result = self._process_document(adapter, ref, rows, context, batch, batch_id)
                if result is None:
                    return success_count, error_count
                s, e = result
                success_count += s
                error_count += e
            except (ArithmeticError, ValueError, SQLAlchemyError) as exc:
                error_count = self._handle_document_error(batch_id, batch, ref, exc, error_count, len(rows))

            self._update_batch_progress(batch, batch_id, success_count, error_count)

        return success_count, error_count

    def _check_batch_cancellation(self, batch: Any, batch_id: str) -> bool:
        """Detiene el worker si el lote ya no le pertenece.

        Devuelve ``True`` cuando debe abandonar el procesamiento: cancelación
        solicitada (estado terminal 8) o pérdida de propiedad porque otra ruta
        (recovery) dejó de tener el lote en proceso (estado 4). Sin este último
        control, un worker aún activo podría seguir creando documentos y
        asientos después de que recovery marcara el lote como fallido (#1203).
        """
        database.session.expire(batch)
        current_batch = database.session.get(ImportBatch, batch_id)
        if not current_batch:
            return True
        if current_batch.cancel_requested:
            result = database.session.execute(
                update(ImportBatch)
                .where(
                    ImportBatch.id == batch_id,
                    ImportBatch.import_status == 4,
                    ImportBatch.cancel_requested.is_(True),
                )
                .values(import_status=8, started_at=None, completed_at=_utc_now())
                .execution_options(synchronize_session=False)
            )
            database.session.commit()
            if (getattr(result, "rowcount", 0) or 0) == 1:
                database.session.expire_all()
                return True
            database.session.expire_all()
            current_batch = database.session.get(ImportBatch, batch_id)
            return current_batch is None or current_batch.import_status != 4 or current_batch.cancel_requested
        if current_batch.import_status != 4:
            return True
        return False

    @staticmethod
    def _transition_execution_status(batch_id: str, target_status: int) -> tuple[bool, int | None]:
        """Cierra un atajo del worker sin pisar cancelación o recuperación."""
        result = database.session.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch_id, ImportBatch.import_status == 4)
            .values(
                import_status=case((ImportBatch.cancel_requested.is_(True), 8), else_=target_status),
                started_at=None,
                completed_at=case(
                    (ImportBatch.cancel_requested.is_(True), _utc_now()),
                    else_=ImportBatch.completed_at,
                ),
            )
            .execution_options(synchronize_session=False)
        )
        transitioned = (getattr(result, "rowcount", 0) or 0) == 1
        database.session.expire_all()
        batch = database.session.get(ImportBatch, batch_id)
        return transitioned, batch.import_status if batch else None

    def _commit_execution_structural_errors(self, batch_id: str, errors: list[ImportBatchError]) -> None:
        """Registra errores solo si el worker conserva el lote frente a cancelación/recovery."""
        transitioned, final_status = self._transition_execution_status(batch_id, 7)
        if transitioned and final_status == 7:
            self._retire_current_errors(batch_id)
            database.session.add_all(errors)
        database.session.commit()

    def _handle_document_error(
        self, batch_id: str, batch: Any, ref: str, exc: Exception, error_count: int, row_count: int
    ) -> int:
        """Maneja error en procesamiento de documento individual."""
        del batch
        database.session.rollback()
        error_count += row_count
        err_record = ImportBatchError(batch_id=batch_id, document_ref=ref, error_type="IMPORT_ERROR", message=str(exc))
        database.session.add(err_record)
        database.session.commit()
        return error_count

    def _update_batch_progress(self, batch: Any, batch_id: str, success_count: int, error_count: int) -> None:
        """Actualiza el progreso del batch durante ejecución."""
        current_batch = database.session.get(ImportBatch, batch_id)
        if current_batch:
            current_batch.processed_rows = min(success_count + error_count, current_batch.total_rows or 0)
            current_batch.success_rows = min(success_count, current_batch.total_rows or 0)
            current_batch.error_rows = min(error_count, current_batch.total_rows or 0)
            database.session.commit()

    def _finalize_execution(self, batch: Any, batch_id: str, success_count: int, error_count: int) -> None:
        """Finaliza la ejecución actualizando estados y contadores.

        La transición terminal se hace con un UPDATE condicional
        ``WHERE import_status = 4`` para no sobrescribir un estado que recovery
        (7) o una cancelación (8) hayan comprometido entre la lectura y la
        escritura del worker (#1203).
        """
        del batch
        current_batch = database.session.get(ImportBatch, batch_id)
        if current_batch is None:
            return
        completed_at = _utc_now()
        target_status = 5 if error_count == 0 else 6
        # Una sola transición atómica: WHERE import_status = 4 protege contra
        # recovery (7) y el CASE resuelve la cancelación contra el valor
        # comprometido al momento del UPDATE, cerrando la carrera en que
        # `/cancel` marca cancel_requested=True entre la lectura y la escritura
        # del worker (#1203).
        result = database.session.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch_id, ImportBatch.import_status == 4)
            .values(
                success_rows=success_count,
                error_rows=error_count,
                started_at=None,
                completed_at=completed_at,
                import_status=case(
                    (ImportBatch.cancel_requested.is_(True), 8),
                    else_=target_status,
                ),
            )
            .execution_options(synchronize_session=False)
        )
        database.session.commit()
        # rowcount == 0 significa que recovery ganó la carrera: el estado 7
        # permanece intacto. La cancelación no produce rowcount 0 porque la
        # propia transición la resuelve a 8. Si el checkpoint ya fijó estado 8,
        # conserva los contadores parciales sin modificar el estado terminal.
        if (getattr(result, "rowcount", 0) or 0) == 0:
            database.session.expire_all()
            current_batch = database.session.get(ImportBatch, batch_id)
            if current_batch and current_batch.import_status == 8 and current_batch.cancel_requested:
                database.session.execute(
                    update(ImportBatch)
                    .where(
                        ImportBatch.id == batch_id,
                        ImportBatch.import_status == 8,
                        ImportBatch.cancel_requested.is_(True),
                    )
                    .values(success_rows=success_count, error_rows=error_count)
                    .execution_options(synchronize_session=False)
                )
                database.session.commit()

    def _handle_execution_error(self, batch_id: str, e: Exception) -> None:
        """Maneja errores fatales durante la ejecución."""
        database.session.rollback()
        result = database.session.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch_id, ImportBatch.import_status == 4)
            .values(
                import_status=case((ImportBatch.cancel_requested.is_(True), 8), else_=7),
                started_at=None,
                completed_at=case(
                    (ImportBatch.cancel_requested.is_(True), _utc_now()),
                    else_=ImportBatch.completed_at,
                ),
            )
            .execution_options(synchronize_session=False)
        )
        if (getattr(result, "rowcount", 0) or 0) == 1:
            database.session.expire_all()
            current_batch = database.session.get(ImportBatch, batch_id)
            if current_batch and current_batch.import_status != 8:
                error_type = "RESOURCE_LIMIT" if isinstance(e, ImportReadLimitError) else "FATAL_ERROR"
                err_record = ImportBatchError(batch_id=batch_id, error_type=error_type, message=str(e))
                database.session.add(err_record)
        database.session.commit()

    def _group_by_reference(
        self, columns: List[str], rows: List[Dict[str, Any]], adapter: Any | None = None
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Agrupa filas solo cuando el adaptador usa una referencia documental."""
        if adapter is not None and not getattr(adapter, "group_by_reference", True):
            return {f"row_{i}": [_IndexedImportRow(row, i + 1)] for i, row in enumerate(rows)}

        reference_column = next(
            (column for column in ("document_ref", "reference", "document_reference") if column in columns), None
        )
        if reference_column is None:
            return {f"row_{i}": [_IndexedImportRow(row, i + 1)] for i, row in enumerate(rows)}

        docs: Dict[str, List[Dict[str, Any]]] = {}
        for row_number, row in enumerate(rows, start=1):
            ref = str(row.get(reference_column) or "no_ref")
            if ref not in docs:
                docs[ref] = []
            docs[ref].append(_IndexedImportRow(row, row_number))
        return docs
