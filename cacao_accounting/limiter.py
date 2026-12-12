# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Módulo para el control de peticiones y prevención de ataques de fuerza bruta (Rate Limiting)."""

from typing import Any, Callable
from flask import Flask

from cacao_accounting.runtime_mode import is_desktop_mode

try:
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address

    _has_limiter = True
except ImportError:
    _has_limiter = False


class DummyLimiter:
    """Fallback cuando flask-limiter no está instalado."""

    def init_app(self, app: Flask) -> None:
        """Inicialización dummy."""

    def limit(self, limit_value: str, *args: Any, **kwargs: Any) -> Callable[[Any], Any]:
        """Decorador dummy."""
        del limit_value

        def decorator(f: Any) -> Any:
            return f

        return decorator

    def shared_limit(self, limit_value: str, *args: Any, **kwargs: Any) -> Callable[[Any], Any]:
        """Decorador dummy para límite compartido."""
        del limit_value

        def decorator(f: Any) -> Any:
            return f

        return decorator


def _crear_limiter() -> Any:
    """Instancia el limitador según la disponibilidad de Flask-Limiter."""
    if _has_limiter:
        # El storage no se pasa en el constructor: flask-limiter prioriza el
        # valor del constructor sobre RATELIMIT_STORAGE_URI y un valor literal
        # "memory://" anularía silenciosamente el Redis del despliegue Cloud.
        return Limiter(
            key_func=get_remote_address,
            storage_uri=None,
            # Conserva los límites de cada ruta si Redis deja de estar disponible.
            # Los contadores de respaldo son locales a cada proceso.
            in_memory_fallback_enabled=True,
        )
    return DummyLimiter()


limiter = _crear_limiter()


def init_limiter(app: Flask) -> None:
    """Configura e inicializa el limitador de peticiones en la aplicación."""
    from cacao_accounting.config import TESTING_MODE
    from cacao_accounting.runtime_mode import is_truthy

    if "MODO_ESCRITORIO" in app.config:
        desktop = is_truthy(app.config.get("MODO_ESCRITORIO"))
    else:
        desktop = is_desktop_mode()

    if not _has_limiter:
        if not desktop:
            raise RuntimeError("Flask-Limiter es obligatorio en modo Cloud")
        return

    enabled = not desktop and not TESTING_MODE

    app.config["RATELIMIT_ENABLED"] = enabled

    if enabled:
        storage_uri = app.config.get("RATELIMIT_STORAGE_URI") or "memory://"
        app.config["RATELIMIT_STORAGE_URI"] = storage_uri

    limiter.init_app(app)


def rate_limit_blueprint(blueprint: Any, limit_value: str = "60 per minute") -> None:
    """Aplica un límite de velocidad a un Blueprint."""
    if _has_limiter:
        limiter.limit(limit_value)(blueprint)
