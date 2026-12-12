# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Utilidad para iniciar el servidor local WSGI usando Waitress."""

# ---------------------------------------------------------------------------------------
# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from waitress import serve  # type: ignore[import-untyped]

# ---------------------------------------------------------------------------------------
# Recursos locales
# ---------------------------------------------------------------------------------------
from cacao_accounting import create_app
from cacao_accounting.config import HOST, PORT, THREADS, configuracion
from cacao_accounting.logs import log

# <---------------------------------------------------------------------------------------------> #
# Esta es la aplicación por defecto.
# Utiliza la configuración predeterminada, por lo tanto se recomienda establecer los parametros de
# configuracíón desde las variables de entorno.
app = create_app(configuracion)


def server() -> None:
    """Ejecuta la aplicacion con Waitress como servidor WSGI."""
    from cacao_accounting.database.helpers import verifica_coneccion_db, verificar_esquema_base_datos

    log.info("Iniciando Cacao Accounting.")
    if not verifica_coneccion_db(app):
        log.error("No se logro conectar a la base de datos.")
        raise SystemExit(1)

    try:
        with app.app_context():
            verificar_esquema_base_datos(permitir_migrar=False)
    except Exception as exc:
        log.critical(str(exc))
        raise SystemExit(1) from exc

    try:
        log.info("Iniciando servidor WSGI en {host}:{puerto}.", host=HOST, puerto=PORT)
        serve(app, host=HOST, port=int(PORT), threads=int(THREADS))
    except OSError as exc:
        # Un puerto ocupado no es un arranque exitoso: el servicio no debe
        # reportar éxito con el servidor caído (#1905).
        log.error("Puerto {PORT} actualmente en uso.")
        raise SystemExit(1) from exc
