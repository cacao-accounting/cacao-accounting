# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""
Interface principal de la aplicacion.

Aquí creamos la función que define la "app" que se ejecuta en el servidor
WSGI.
"""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# ---------------------------------------------------------------------------------------
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from os import environ
from secrets import token_urlsafe
from sqlalchemy.exc import SQLAlchemyError

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from flask import Flask, session
from flask_alembic import Alembic
from flask_login import current_user
from werkzeug.middleware.proxy_fix import ProxyFix

# ---------------------------------------------------------------------------------------
# Recursos locales
# ---------------------------------------------------------------------------------------
from cacao_accounting.admin import admin
from cacao_accounting.api import api
from cacao_accounting.app import cacao_app as main_app
from cacao_accounting.auth import administrador_sesion, login
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.bancos import bancos
from cacao_accounting.compras import compras
from cacao_accounting.config import (
    DIRECTORIO_ARCHIVOS,
    DIRECTORIO_PLANTILLAS,
    TESTING_MODE,
)
from cacao_accounting.contabilidad import contabilidad
from cacao_accounting.database import database
from cacao_accounting.database.helpers import (
    batch_number,
    entidades_creadas,
    obtener_id_modulo_por_nombre,
)
from cacao_accounting.exceptions.mensajes import ERROR2
from cacao_accounting.logs import log
from cacao_accounting.messaging.email import can_send_transaction_emails
from cacao_accounting.module_badges import module_badge
from cacao_accounting.imports.routes import imports
from cacao_accounting.imports.utils.recovery import recover_crashed_batches
from cacao_accounting.inventario import inventario
from cacao_accounting.printing.routes import printing_public
from cacao_accounting.printing.admin_routes import printing_admin
from cacao_accounting.printing import init_printing
from cacao_accounting.modulos import (
    registrar_modulos_adicionales,
    validar_modulo_activo,
)
from cacao_accounting.reportes import reportes
from cacao_accounting.runtime_mode import force_single_entity, is_cloud_mode, is_desktop_mode, is_truthy
from cacao_accounting.setup import setup_ as setup_wizard
from cacao_accounting.site_branding import site_branding
from cacao_accounting.ventas import ventas
from cacao_accounting.portal import portal as portal_blueprint
from cacao_accounting.contabilidad.balance_confirmation_bp import balance_confirmations_bp
from cacao_accounting.version import PRERELEASE
from flask_babel import Babel

from cacao_accounting.i18n import _, _get_locale, _get_timezone

alembic = Alembic()
babel = Babel()


def command() -> None:  # pragma: no cover
    """Interfaz de linea de commandos."""
    from cacao_accounting.cli import linea_comandos_main

    linea_comandos_main()


def iniciar_extenciones(app: Flask | None = None) -> None:
    """Inicializa extenciones."""
    if not (app and isinstance(app, Flask)):
        raise RuntimeError(ERROR2)

    from flask_wtf.csrf import CSRFProtect
    from cacao_accounting.limiter import init_limiter
    from cacao_accounting.cache import init_cache

    csrf = CSRFProtect()
    csrf.init_app(app)
    alembic.init_app(app)
    database.init_app(app)
    from cacao_accounting.internal_control_service import register_internal_controls

    register_internal_controls()
    administrador_sesion.init_app(app)
    babel.init_app(app, locale_selector=_get_locale, timezone_selector=_get_timezone)
    init_cache(app)
    init_limiter(app)


def registrar_rutas_predeterminadas(app: Flask | None = None) -> None:
    """Registra rutas predeterminadas."""
    if app and isinstance(app, Flask):
        from flask import render_template
        from flask_wtf.csrf import CSRFError
        from cacao_accounting.logistics import incoterm_options

        @app.context_processor
        def inject_logistics_options():
            """Expose active Incoterms to all transaction form macros."""
            return {"incoterm_options": incoterm_options()}

        @app.errorhandler(CSRFError)
        def error_csrf(error):
            """Registra el motivo de un rechazo CSRF y devuelve la página 400."""
            log.warning("Solicitud rechazada por CSRF: {}", error.description)
            return render_template("400.html"), 400

        @app.errorhandler(404)
        def error_404(error):
            """Pagina personalizada para recursos no encontrados."""
            if error:
                return render_template("404.html"), 404

        @app.errorhandler(403)
        def error_403(error):
            """Pagina personalizada para solicitar acceso a recursos no autorizados."""
            if error:
                return render_template("403.html"), 403

        @app.errorhandler(400)
        def error_400(error):
            """Pagina personalizada para solicitar invalida."""
            if error:
                return render_template("400.html"), 400

    else:
        raise RuntimeError(ERROR2)


def registrar_blueprints(app: Flask | None = None) -> None:
    """Registra blueprints por defecto."""
    if app and isinstance(app, Flask):
        with app.app_context():
            app.register_blueprint(admin)
            app.register_blueprint(api)
            app.register_blueprint(main_app)
            app.register_blueprint(login)
            app.register_blueprint(site_branding)
            registrar_modulos_adicionales(app)
            # Main Modules
            app.register_blueprint(bancos, url_prefix="/cash_management")
            app.register_blueprint(contabilidad, url_prefix="/accounting")
            app.register_blueprint(compras, url_prefix="/buying")
            app.register_blueprint(inventario, url_prefix="/inventory")
            app.register_blueprint(reportes)
            app.register_blueprint(ventas, url_prefix="/sales")
            app.register_blueprint(setup_wizard, url_prefix="/setup")
            app.register_blueprint(imports, url_prefix="/imports")
            app.register_blueprint(printing_public)
            app.register_blueprint(printing_admin)
            app.register_blueprint(portal_blueprint, url_prefix="/portal")
            app.register_blueprint(balance_confirmations_bp)
            init_printing()

    else:
        raise RuntimeError(ERROR2)


def tiene_acceso_bi_empresa(modulo: str, usuario: str | None) -> bool:
    """Return whether a user may access enterprise analytics for any company.

    The sidebar must use the same upstream RBAC decision as the APIs: a role
    needs the BI action on the module and at least one assigned company.
    Checking the company scope prevents a global BI module permission from
    exposing a link to a user with no company access.
    """
    if not modulo or not usuario:
        return False
    module_id = obtener_id_modulo_por_nombre(modulo)
    if not module_id:
        return False
    permisos_modulo = Permisos(modulo=module_id, usuario=usuario)
    if not permisos_modulo.autorizado or not permisos_modulo.bi:
        return False
    return bool(permisos_modulo.obtener_companias_autorizadas())


def actualiza_variables_globales_jinja(app: Flask | None = None) -> None:
    """Utilidad para asegurar que varios opciones globales esten dispinibles en Jinja2."""
    if app and isinstance(app, Flask):
        with app.app_context():
            app.jinja_env.trim_blocks = True
            app.jinja_env.lstrip_blocks = True
            app.jinja_env.globals.update(validar_modulo_activo=validar_modulo_activo)
            app.jinja_env.globals.update(permisos=Permisos)
            app.jinja_env.globals.update(tiene_acceso_bi_empresa=tiene_acceso_bi_empresa)
            app.jinja_env.globals.update(_=_)
            app.jinja_env.globals.update(locale_actual=_get_locale)
            app.jinja_env.globals.update(MODO_ESCRITORIO=is_desktop_mode())
            app.jinja_env.globals.update(is_desktop_mode=is_desktop_mode)
            app.jinja_env.globals.update(is_cloud_mode=is_cloud_mode)
            from cacao_accounting.site_branding import site_logo_dark_url, site_logo_is_custom, site_logo_url

            app.jinja_env.globals.update(site_logo_url=site_logo_url)
            app.jinja_env.globals.update(site_logo_dark_url=site_logo_dark_url)
            app.jinja_env.globals.update(site_logo_is_custom=site_logo_is_custom)
            app.jinja_env.globals.update(can_send_transaction_emails=can_send_transaction_emails)
            app.jinja_env.globals.update(force_single_entity=force_single_entity)
            app.jinja_env.globals.update(batch_number=batch_number)
            app.jinja_env.globals.update(TESTING=TESTING_MODE)
            # En las plantillas no se utiliza el termino permiso para evitar un conflicto de nombre
            # se utiliza "acceso", para ello al inicio de cada plantilla se debe establecer el
            # nivel del permiso de cada usuario agregando la siguiente linea:
            # {% set acceso = permisos(modulo=id_modulo(modulo), usuario=usuario.id)%}
            # donde modulo es uno de "accounting", "cash", "purchases", "inventory", "sales"
            # puede ser que modulos adicionales se encuentren instalados en el sistema, pero esos
            # son los 5 modulos predeterminados del sistema.
            # El sistema de permisos verifica los siguientes accesos predeterminados:
            # "actualizar", "anular", "autorizar", "bi", "cerrar", "configurar", "consultar",
            # "corregir", "crear", "editar", "eliminar", "importar", "listar", "reportes",
            # "solicitar", "validar" y "validar_solicitud"
            app.jinja_env.globals.update(id_modulo=obtener_id_modulo_por_nombre)
            app.jinja_env.globals.update(usuario=current_user)
            app.jinja_env.globals.update(entidades_creadas=entidades_creadas)
            app.jinja_env.globals.update(document_currency_code=document_currency_code)
            app.jinja_env.globals.update(format_money_with_currency=format_money_with_currency)
            app.jinja_env.globals.update(format_amount_for_currency=format_amount_for_currency)
            app.jinja_env.globals.update(currency_decimals_map=currency_decimals_map)
            from cacao_accounting.contabilidad.recurring_journal_service import recurring_frequency_label

            app.jinja_env.globals.update(recurring_frequency_label=recurring_frequency_label)
            app.jinja_env.filters.update(format_currency=format_money_with_currency)
            app.jinja_env.globals.update(format_quantity=format_quantity)
            app.jinja_env.globals.update(module_badge=module_badge)
            app.jinja_env.globals.update(collaboration_active_users=collaboration_active_users)
            app.jinja_env.globals.update(document_collaboration_tasks=document_collaboration_tasks)
            app.jinja_env.globals.update(current_user_open_task_count=current_user_open_task_count)
            app.jinja_env.globals.update(pending_approval_count=pending_approval_count)
            app.jinja_env.globals.update(audit_action_label=audit_action_label)
            from cacao_accounting.document_authorship import document_authorship

            app.jinja_env.globals.update(document_authorship=document_authorship)
            app.jinja_env.globals.update(transaction_form_i18n=_transaction_form_i18n_labels)
            from cacao_accounting.timezone_context import effective_timezone

            app.jinja_env.globals.update(cacao_timezone=effective_timezone)

            def get_balance_confirmations_history(party_id: str, party_type: str, company: str | None = None):
                from cacao_accounting.company_context import authorized_company_codes
                from cacao_accounting.database import BalanceConfirmation, database
                from sqlalchemy import select

                authorized = set(authorized_company_codes())
                if company:
                    authorized &= {company}
                if not authorized:
                    return []
                stmt = (
                    select(BalanceConfirmation)
                    .where(
                        BalanceConfirmation.party_id == party_id,
                        BalanceConfirmation.party_type == party_type,
                        BalanceConfirmation.company.in_(authorized),
                    )
                    .order_by(BalanceConfirmation.created.desc())
                )
                return list(database.session.execute(stmt).scalars().all())

            app.jinja_env.globals.update(get_balance_confirmations_history=get_balance_confirmations_history)

            from cacao_accounting.document_flow.tracing import get_create_actions

            app.jinja_env.globals.update(get_document_create_actions=get_create_actions)
            from cacao_accounting.document_flow.status import calculate_document_status

            app.jinja_env.globals.update(document_status_info=calculate_document_status)
            app.jinja_env.globals.update(document_print_pdf_supported=document_print_pdf_supported)
            from cacao_accounting.attachment_service import attachment_reference_allows_edit, list_attachments

            app.jinja_env.globals.update(get_document_attachments=list_attachments)
            app.jinja_env.globals.update(attachments_editable=attachment_reference_allows_edit)
            # now available globally in templates
            app.jinja_env.globals.update(now=datetime.now)
            app.jinja_env.globals.update(getattr=getattr)
            if PRERELEASE:
                app.jinja_env.globals.update(development=True)

    else:
        raise RuntimeError(ERROR2)


def document_currency_code(document: object | None) -> str:
    """Return the display currency code for a transactional document."""
    if document is None:
        return ""
    for attr in ("transaction_currency", "currency", "base_currency"):
        value = getattr(document, attr, None)
        if value:
            return str(value)
    company = getattr(document, "company", None) or getattr(document, "entity", None)
    if not company:
        return ""
    from cacao_accounting.database import Entity

    entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalars().first()
    return str(getattr(entity, "currency", "") or "")


def _decimal_for_display(value: object | None) -> Decimal:
    """Normalize template values before numeric formatting."""
    if value in (None, ""):
        return Decimal("0")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _currency_decimals_map() -> dict[str, int]:
    """Return the configured decimal precision per currency for this request.

    La tabla ``Currency`` es pequeña y se consulta una vez por request; el
    resultado se guarda en ``flask.g`` para que las múltiples llamadas del
    helper y las plantillas no generen una consulta por importe.
    """
    from flask import g, has_app_context

    if not has_app_context():
        return {}
    cached = getattr(g, "_cacao_currency_decimals", None)
    if cached is not None:
        return cached
    from cacao_accounting.database import Currency

    try:
        rows = database.session.execute(database.select(Currency.code, Currency.decimals)).all()
    except SQLAlchemyError:
        rows = []
    values: dict[str, int] = {}
    for code, decimals in rows:
        try:
            values[str(code)] = max(0, min(int(decimals if decimals is not None else 2), 8))
        except (TypeError, ValueError):
            values[str(code)] = 2
    g._cacao_currency_decimals = values
    return values


def currency_decimals_map() -> dict[str, int]:
    """Expose the request-scoped currency precision map to templates."""
    return _currency_decimals_map()


def format_amount_for_currency(value: object | None, currency_code: str | None = "") -> str:
    """Format an amount with thousands separators and the currency's precision."""
    decimals = _currency_decimals_map().get(str(currency_code or ""), 2)
    return f"{_decimal_for_display(value):,.{decimals}f}"


def format_money_with_currency(value: object | None, currency_code: str | None = "") -> str:
    """Format money with thousands separators and the currency's precision."""
    amount = format_amount_for_currency(value, currency_code)
    return f"{currency_code} {amount}" if currency_code else amount


def format_quantity(value: object | None) -> str:
    """Format operational quantities with four decimals."""
    return f"{_decimal_for_display(value):,.4f}"


def collaboration_active_users(document_type: str | None = None, company: str | None = None) -> list:
    """Active users scoped to the document's company and module (#1598).

    El selector de asignaciones de un documento debe ofrecer únicamente
    destinatarios con acceso a la compañía del documento y permiso de consulta
    en su módulo dueño. Sin ``document_type`` se conserva el alcance general
    por compañías del usuario.
    """
    if not is_cloud_mode():
        return []
    from cacao_accounting.collaboration_service import active_users
    from cacao_accounting.company_context import authorized_company_codes

    alcance = authorized_company_codes()
    if not alcance:
        return []
    if company is not None and company not in alcance:
        return []
    target_companies = [company] if company else alcance
    module = _collaboration_module_for_document(document_type)
    return active_users(companies=target_companies, module=module)


def _collaboration_module_for_document(document_type: str | None) -> str | None:
    """Devuelve el módulo dueño del documento, si lo declara."""
    if not document_type:
        return None
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    spec = DOCUMENT_TYPES.get(document_type)
    if spec is None:
        return None
    module = spec.permission_module or spec.module
    if not module or module == "general":
        return None
    return module


def document_collaboration_tasks(document_type: str, document_id: str) -> list:
    """Return document tasks for collaboration widgets."""
    if not is_cloud_mode():
        return []
    from cacao_accounting.collaboration_service import list_document_tasks

    return list_document_tasks(document_type, document_id)


def current_user_open_task_count() -> int:
    """Return current user's open cloud task count for navigation badges."""
    if not is_cloud_mode() or not current_user or not current_user.is_authenticated:
        return 0
    from cacao_accounting.collaboration_service import open_task_count

    return open_task_count(str(current_user.id))


def document_print_pdf_supported(document_type: str, document_id: str, company: str | None = None) -> bool:
    """Indica si la plantilla efectiva admite PDF sin romper el detalle si falla la resolución."""
    if not current_user or not current_user.is_authenticated:
        return False
    company_code = str(company or getattr(current_user, "company", "") or "")
    if not company_code:
        return True
    try:
        from cacao_accounting.printing.exceptions import PrintingError
        from cacao_accounting.printing.service import PrintService

        return PrintService().template_is_fixed_size(document_type, document_id, current_user, company_code)
    except (PrintingError, SQLAlchemyError, ValueError):
        return True


def pending_approval_count() -> int:
    """Return count of pending approval requests visible to the current user."""
    if not is_cloud_mode() or not current_user or not current_user.is_authenticated:
        return 0
    try:
        from cacao_accounting.admin.services import visible_pending_approval_items

        return len(visible_pending_approval_items())
    except SQLAlchemyError:
        return 0


def audit_action_label(action: str) -> str:
    """Return localized display text for every allowed audit action (#1968)."""
    labels = {
        "created": _("creó el documento"),
        "updated": _("actualizó el documento"),
        "submitted": _("envió el documento"),
        "approved": _("aprobó el documento"),
        "cancelled": _("anuló el documento"),
        "rejected": _("rechazó el documento"),
        "reversed": _("revirtió el documento"),
        "reversal_draft_created": _("creó el borrador de reversión"),
        "imported": _("importó registros"),
        "reconciled": _("concilió"),
        "partially_reconciled": _("concilió parcialmente"),
        "closed": _("cerró"),
        "reopened": _("reabrió"),
        "commented": _("comentó"),
        "uploaded": _("adjuntó un archivo"),
        "downloaded": _("descargó un archivo"),
        "deleted": _("eliminó"),
        "download_attempted": _("intentó descargar"),
        "delete_attempted": _("intentó eliminar"),
        "update_attempted": _("intentó actualizar"),
        "cleanup_failed": _("falló la limpieza"),
        "cleanup_resolved": _("limpieza resuelta"),
        "task_created": _("asignó una tarea"),
        "task_status_changed": _("cambió el estado de una tarea"),
        "task_completed": _("completó una tarea"),
        "task_cancelled": _("canceló una tarea"),
        "approval_requested": _("solicitó aprobación"),
        "approval_review_link_prepared": _("preparó revisión de aprobación vía MCP"),
        "cancellation_requested": _("solicitó anulación"),
        "balance_confirmation_created": _("creó una confirmación de saldos"),
        "balance_confirmation_sent": _("envió una confirmación de saldos"),
        "balance_confirmation_resent": _("reenvió una confirmación de saldos"),
        "balance_confirmation_viewed": _("consultó una confirmación de saldos"),
        "balance_confirmation_verified": _("verificó una confirmación de saldos"),
        "balance_confirmation_confirmed": _("confirmó saldos"),
        "balance_confirmation_disputed": _("disputó saldos"),
        "balance_confirmation_cancelled": _("anuló una confirmación de saldos"),
        "balance_confirmation_expired": _("confirmación de saldos expirada"),
        "email_sent": _("envió un correo"),
        "login_failed": _("intento de acceso fallido"),
        "login_unlocked": _("desbloqueó el acceso"),
    }
    return labels.get(action, _("acción registrada"))


def _transaction_form_i18n_labels() -> dict[str, str]:
    """Retorna labels traducidos para formularios transaccionales del frontend.

    Callable que resuelve traducciones en tiempo de ejecución usando Flask-Babel
    y el locale activo (idioma del usuario o del sistema como fallback).

    Las claves usan camelCase porque son el contrato que consume el JavaScript
    de ``static/js/transaction-form.js`` vía ``globalThis.__TXF_I18N__``.
    """
    return {
        # Tipos de documentos operativos
        "purchaseRequest": _("Solicitud de Compra"),
        "purchaseQuotation": _("Solicitud de Cotización"),
        "supplierQuotation": _("Cotización de Proveedor"),
        "purchaseOrder": _("Orden de Compra"),
        "purchaseReceipt": _("Recepción de Compra"),
        "purchaseInvoice": _("Factura de Compra"),
        "salesRequest": _("Pedido de Venta"),
        "salesQuotation": _("Cotización de Venta"),
        "salesOrder": _("Orden de Venta"),
        "deliveryNote": _("Nota de Entrega"),
        "salesInvoice": _("Factura de Venta"),
        "stockEntry": _("Movimiento de Inventario"),
        # Labels de columnas del grid
        "itemCodeLabel": _("Código del item"),
        "itemNameLabel": _("Descripción del item"),
        "uomLabel": _("Unidad de medida"),
        "qtyLabel": _("Cantidad"),
        "rateLabel": _("Precio / Costo Unitario"),
        "amountLabel": _("Precio / Costo Total"),
        # Mensajes de error
        "errorLoadingSource": _("No se pudieron cargar las líneas del documento origen."),
        "errorLoadingSourceDocuments": _("No se pudieron cargar los documentos de origen."),
        "sourceHeaderConflicts": _("La cabecera capturada entra en conflicto con el origen seleccionado."),
        "errorCurrencyRequired": _("La moneda transaccional es obligatoria."),
        "errorLinesRequired": _("El documento requiere al menos una línea."),
        "errorBatchRequired": _("El item {item_code} requiere lote."),
        "errorSerialRequired": _("El item {item_code} requiere número de serie."),
        "errorFormulaNotAllowed": _("El archivo contiene fórmulas. Reemplace las celdas por valores fijos antes de importar."),
        "errorDuplicateHeader": _("El encabezado está duplicado."),
        "errorTaxPreview": _("No se pudo calcular."),
        "errorLoadingSourceStep": _("Espere a que termine la carga del documento origen."),
        # Valores por defecto para líneas fiscales manuales
        "manualTaxConcept": _("Cargo manual"),
    }


def _align_attachment_request_limit(app: Flask) -> None:
    """Normaliza el límite de adjuntos y eleva el tope global de la petición.

    Un adjunto de 25 MB no cabe en el ``MAX_CONTENT_LENGTH`` histórico de
    16 MB. El límite por archivo sigue siendo configurable; el tope global se
    ajusta para no rechazar la petición antes de que el servicio valide el
    tamaño real del archivo.
    """
    raw_limit = app.config.get("ATTACHMENT_MAX_FILE_SIZE")
    attachment_limit = 25 * 1024 * 1024
    if raw_limit is not None:
        try:
            attachment_limit = int(raw_limit)
        except (TypeError, ValueError):
            attachment_limit = 25 * 1024 * 1024
    if attachment_limit <= 0:
        attachment_limit = 25 * 1024 * 1024
    app.config["ATTACHMENT_MAX_FILE_SIZE"] = attachment_limit
    try:
        request_limit = int(app.config.get("MAX_CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        request_limit = 0
    app.config["MAX_CONTENT_LENGTH"] = max(request_limit, attachment_limit)


def create_app(ajustes: dict | None = None) -> Flask:
    """Aplication factory."""
    cacao_app = Flask(
        "cacao_accounting",
        template_folder=DIRECTORIO_PLANTILLAS,
        static_folder=DIRECTORIO_ARCHIVOS,
    )

    # Configurar límites por defecto
    cacao_app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
    cacao_app.config["ATTACHMENT_MAX_FILE_SIZE"] = 25 * 1024 * 1024

    # Configurar cookies de sesión
    cacao_app.config["SESSION_COOKIE_SECURE"] = _session_cookie_secure_default()
    cacao_app.config["SESSION_COOKIE_HTTPONLY"] = True
    cacao_app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    cacao_app.config["WTF_CSRF_SSL_STRICT"] = _csrf_ssl_strict_default()

    if ajustes:
        cacao_app.config.from_mapping(ajustes)

    if is_truthy(cacao_app.config.get("TRUST_PROXY_HEADERS")):
        setattr(cacao_app, "wsgi_app", ProxyFix(cacao_app.wsgi_app, x_for=1, x_proto=1, x_host=1))

    _align_attachment_request_limit(cacao_app)

    _configure_app_secret_key(cacao_app)
    _register_app_hooks(cacao_app)

    actualiza_variables_globales_jinja(app=cacao_app)
    iniciar_extenciones(app=cacao_app)
    registrar_blueprints(app=cacao_app)
    registrar_rutas_predeterminadas(app=cacao_app)

    with cacao_app.app_context():
        try:
            recover_crashed_batches()
        except SQLAlchemyError as e:
            log.error("Error al recuperar lotes de importación: {}", e)

    return cacao_app


def _security_enabled(name: str) -> bool:
    """Keep protection enabled unless explicitly disabled by the operator."""
    return environ.get(name, "").strip().lower() not in {"0", "false", "no", "n", "off"}


def _session_cookie_secure_default() -> bool:
    """Return the session-cookie policy configured for the current server."""
    return _security_enabled("CACAO_SESSION_COOKIE_SECURE")


def _csrf_ssl_strict_default() -> bool:
    """Return whether CSRF must compare HTTPS referrer and host strictly."""
    return _security_enabled("CACAO_CSRF_SSL_STRICT")


def _configure_app_secret_key(app: Flask) -> None:
    """Configure the application key and record whether it is stable across processes."""
    if app.config.get("SECRET_KEY"):
        app.config["AUTH_TOKEN_KEY_STABLE"] = True
        return
    if app.config.get("TESTING"):
        app.config["SECRET_KEY"] = "-".join(("test", "secret", "key"))
        app.config["AUTH_TOKEN_KEY_STABLE"] = True
        return
    app.config["SECRET_KEY"] = token_urlsafe(32)
    app.config["AUTH_TOKEN_KEY_STABLE"] = False


def _register_app_hooks(app: Flask) -> None:
    """Register request hooks used by the application factory."""

    @app.before_request
    def before_request():  # pragma: no cover
        """Establece un periodo de 30 minutos de valides de la sesión."""
        session.permanent = True
        app.permanent_session_lifetime = timedelta(minutes=30)

    @app.after_request
    def add_security_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "connect-src 'self' https://cdn.jsdelivr.net; "
            "img-src 'self' data:; "
            "font-src 'self' https://cdn.jsdelivr.net; "
            "manifest-src 'self'; "
            "worker-src 'self'; "
            "frame-ancestors 'none'"
        )
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["Referrer-Policy"] = "same-origin"
        return response


# <---------------------------------------------------------------------------------------------> #
# La logica de negocios se define en cada módulo respectivo.
# <---------------------------------------------------------------------------------------------> #
