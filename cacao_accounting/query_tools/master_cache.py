"""Caché opcional de páginas de maestros autorizadas para consultas de agentes."""

import json
from functools import wraps
from hashlib import sha256
from secrets import token_hex
from typing import Any, Callable

from flask import current_app
from sqlalchemy.engine import Connection

from cacao_accounting.cache import _redis_cache_is_enabled, cache
from cacao_accounting.database import database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.pagination import paginate
from cacao_accounting.query_tools.permissions import validate_permission

_MAX_BYTES = 128 * 1024
_Handler = Callable[..., dict[str, Any]]


def _version(connection: Connection) -> tuple[Any, ...] | None:
    """Identifica lecturas confirmadas sin publicar datos de transacciones locales."""
    if connection.dialect.name == "postgresql":
        row = connection.exec_driver_sql(
            "SELECT txid_current_snapshot()::text, txid_current_if_assigned(), current_database(), current_user, "
            "current_schemas(true), current_setting('transaction_isolation')"
        ).one()
        if row[1] is not None or row[5] != "read committed":
            return None
        return (str(connection.engine.url), *row)
    if connection.dialect.name == "sqlite":
        # data_version solo es comparable en la misma conexión física.
        driver = connection.connection.driver_connection
        if driver.in_transaction:
            return None
        if "master_cache_id" not in connection.info:
            connection.info["master_cache_id"] = token_hex(16)
        external = connection.exec_driver_sql("SELECT data_version FROM pragma_data_version").scalar_one()
        return (connection.info["master_cache_id"], driver.total_changes, external)
    return None


def _cache_key(context: QueryContext, name: str, arguments: dict[str, Any], version: tuple[Any, ...]) -> str:
    """Aísla principal, compañía, filtros, permisos y versión sin exponerlos en Redis."""
    principal = (
        context.user_id,
        context.is_service_principal,
        context.source,
        context.source_client,
        sorted(context.permissions),
    )
    payload = json.dumps([version, principal, name, arguments], sort_keys=True, separators=(",", ":"))
    return "discovery:v1:" + sha256(payload.encode()).hexdigest()


def _read_page(handler: _Handler, context: QueryContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """Reutiliza páginas pequeñas y descarta lecturas atravesadas por una escritura."""
    if not context.user_id or not _redis_cache_is_enabled():
        return handler(context=context, **arguments)
    if context.source == "mcp" and current_app.extensions.get("mcp_private_cache"):
        return handler(context=context, **arguments)
    connection = database.session.connection()
    version = _version(connection)
    if version is None:
        return handler(context=context, **arguments)
    try:
        key = _cache_key(context, handler.__name__, arguments, version)
        encoded = cache.get(key)
        if isinstance(encoded, bytes) and len(encoded) <= _MAX_BYTES:
            page = json.loads(encoded)
            if isinstance(page, dict) and page["provenance"]["company_id"] == arguments["company_id"]:
                return page
    except Exception:
        return handler(context=context, **arguments)

    page = handler(context=context, **arguments)
    if _version(connection) != version:
        return page
    try:
        encoded = json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()
        if len(encoded) <= _MAX_BYTES:
            cache.set(key, encoded, timeout=60)
    except Exception:
        return page
    return page


def authorized_master_page(permission: str, module: str) -> Callable[[_Handler], _Handler]:
    """Comprueba los permisos y la paginación antes de cada acceso a Redis."""

    def decorate(handler: _Handler) -> _Handler:
        """Conserva la firma pública de la herramienta."""

        @wraps(handler)
        def read(
            *, context: QueryContext, company_id: str, page: int = 1, page_size: int = 100, **filters: Any
        ) -> dict[str, Any]:
            """Valida el alcance vigente incluso para una página ya almacenada."""
            validate_permission(context, permission, module, company_id)
            current, size = paginate(page, page_size)
            arguments = dict(filters, company_id=company_id, page=current, page_size=size)
            return _read_page(handler, context, arguments)

        return read

    return decorate
