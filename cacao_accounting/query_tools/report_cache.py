"""Reutiliza informes autorizados de tamaño acotado entre consultas concurrentes."""

import json
from datetime import date
from functools import wraps
from typing import Any

from flask import current_app
from flask_babel import get_locale

from cacao_accounting.cache import _redis_cache_is_enabled, cache
from cacao_accounting.database import database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.master_cache import _Handler, _MAX_BYTES, _cache_key, _version
from cacao_accounting.query_tools.permissions import validate_permission

REPORTS = {
    "accounting.get_trial_balance",
    "accounting.get_general_ledger",
    "accounting.get_income_statement",
    "accounting.get_balance_sheet",
    "accounting.get_account_summary",
    "inventory.get_kardex",
    "inventory.get_existence",
    "inventory.get_stock_balance",
    "inventory.get_valuation",
}


def _lookup(client: Any, key: str, company: str) -> dict[str, Any] | None:
    """Lee JSON sin deserializar objetos Python desde el backend compartido."""
    raw = client.get(key)
    if raw and len(raw) <= _MAX_BYTES:
        result = json.loads(raw)
        if isinstance(result, dict) and result["provenance"]["company_id"] == company:
            return result
    return None


def _acquire(client: Any, key: str) -> Any:
    """Acota la espera de otros agentes y expira el bloqueo si muere el proceso."""
    lock = client.lock(key + ":flight", timeout=30, blocking_timeout=2, sleep=0.05)
    return lock if lock.acquire() else None


def _release(lock: Any) -> None:
    """Una caída de Redis no debe ocultar el resultado ni errores del informe."""
    from redis.exceptions import RedisError

    try:
        lock.release()
    except (RedisError, OSError):
        current_app.logger.warning("No se pudo liberar el bloqueo del informe")


def cached_report(handler: _Handler, name: str, permission: str, module: str) -> _Handler:
    """Verifica permisos en cada lectura y evita publicar transacciones sin confirmar."""

    @wraps(handler)
    def read(*, context: QueryContext, company_id: str, **filters: Any) -> dict[str, Any]:
        """Aísla cada página por usuario, filtros, idioma y versión de datos."""
        args = dict(filters, company_id=company_id)
        if not context.user_id or not _redis_cache_is_enabled():
            return handler(context=context, **args)
        validate_permission(context, permission, module, company_id)
        connection = database.session.connection()
        version = _version(connection)
        if version is None:
            return handler(context=context, **args)
        from redis.exceptions import RedisError

        lock = None
        try:
            try:
                scope = (*version, str(get_locale()), date.today().isoformat(), current_app.secret_key)
                key = "report:v1:" + _cache_key(context, name, args, scope)
                client = cache.cache._write_client  # pylint: disable=protected-access
                hit = _lookup(client, key, company_id)
                if hit is None:
                    lock = _acquire(client, key)
                    hit = _lookup(client, key, company_id)
            except (RedisError, OSError, AttributeError, KeyError, ValueError, TypeError):
                return handler(context=context, **args)
            if hit is not None and _version(connection) == version:
                return hit
            page = handler(context=context, **args)
            if lock is not None and _version(connection) == version:
                _publish(client, key, page)
            return page
        finally:
            if lock is not None:
                _release(lock)

    return read


def _publish(client: Any, key: str, page: dict[str, Any]) -> None:
    """Omite páginas grandes o que perderían información al pasar por JSON."""
    from redis.exceptions import RedisError

    try:
        raw = json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) <= _MAX_BYTES and json.loads(raw) == page:
            client.set(key, raw, ex=60)
    except (RedisError, OSError, ValueError, TypeError):
        current_app.logger.debug("Informe sin caché")
