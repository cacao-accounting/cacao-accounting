# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""End point para peticiones realizadas vía api."""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# --------------------------------------------------------------------------------------
from functools import wraps
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from typing import Any, cast
from urllib.parse import unquote, urlparse

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from cacao_accounting.attachment_service import (
    ATTACHMENT_MASTER_MODULES,
    AttachmentError,
    delete_attachment,
    delete_item_image,
    document_allows_attachment_edit,
    get_attachment_file,
    get_item_image_file,
    list_attachments,
    log_attachment_access_denied,
    log_attachment_downloaded,
    reconcile_pending_attachment_cleanups,
    update_attachment_metadata,
    upload_attachment,
    upload_item_image,
)
from jwt import decode
from jwt.exceptions import PyJWTError
from werkzeug.exceptions import HTTPException
from werkzeug.routing import RequestRedirect

# ---------------------------------------------------------------------------------------
# Recursos locales
# ---------------------------------------------------------------------------------------
from cacao_accounting.document_flow import (
    DocumentFlowError,
    close_document_balances,
    close_line_balance,
    create_target_document,
    get_document_flow_items,
    get_pending_lines as get_pending_lines,
    list_source_documents,
    payment_reconciliation_candidates,
)
from cacao_accounting.document_flow.payment import (
    PaymentReferenceCandidateRequest,
    PaymentReferenceValuationContext,
    payment_reference_candidates,
)
from cacao_accounting.collaboration_service import (
    CollaborationError,
    abort_for_collaboration_error,
    add_document_comment,
    active_users,
    create_document_task,
    document_url,
    list_user_tasks,
    open_task_count,
    update_task_status,
)
from cacao_accounting.database import (
    CompanyParty,
    Entity,
    FileAttachment,
    Party,
    StockBin,
    database,
)
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.decorators import exige_acceso_compania, exige_acceso_compania_cualquiera
from cacao_accounting.api.dashboard import user_can_access_company
from cacao_accounting.company_context import authorized_company_codes, explicit_company_grants
from cacao_accounting.document_flow.registry import (
    DOCUMENT_TYPES,
    DocumentType,
    get_document_type,
    normalize_doctype,
)
from cacao_accounting.document_flow.repository import (
    document_matches_type,
    get_document,
    get_document_company,
    get_document_item,
)
from cacao_accounting.document_flow.service import (
    _logistics_line_projection,
    get_pending_delivery_logistics,
    get_source_items,
)
from cacao_accounting.i18n import _
from cacao_accounting.document_flow.status import document_status_payload
from cacao_accounting.document_flow.tree import build_document_flow_tree
from cacao_accounting.fiscal_preview_service import fiscal_preview, get_fiscal_document_profile
from cacao_accounting.cache import user_scoped_cache
from cacao_accounting.search_select import SearchSelectError, search_select
from cacao_accounting.party_management import companias_autorizadas_por_accion
from cacao_accounting.api.line_import import line_import_bp
from cacao_accounting.api.dashboard import dashboard_api
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.limiter import rate_limit_blueprint
from cacao_accounting.ventas.services import resolve_sales_catalog_price

api = Blueprint("api", __name__, template_folder="templates")
api.register_blueprint(line_import_bp)
api.register_blueprint(dashboard_api)

HOME_ENDPOINT = "cacao_app.pagina_inicio"
_CACHEABLE_SMART_SELECT_DOCTYPES = frozenset(
    {
        "account",
        "account_code",
        "account_id",
        "business_unit",
        "business_unit_id",
        "company",
        "cost_center",
        "cost_center_id",
        "customer",
        "item",
        "party",
        "project",
        "project_id",
        "supplier",
        "unit",
        "unit_id",
    }
)

rate_limit_blueprint(api)
rate_limit_blueprint(line_import_bp)
rate_limit_blueprint(dashboard_api)


def _freeze_search_filters(filters: dict[str, list[str]]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Convert request filters into a stable, cache-key-safe representation."""
    return tuple(sorted((key, tuple(values)) for key, values in filters.items()))


@user_scoped_cache("smart-select-master-data")
def _cached_master_data_search(
    doctype: str,
    query: str,
    filters: tuple[tuple[str, tuple[str, ...]], ...],
    limit: int | None,
    company_scope: tuple[str, ...],
) -> dict[str, Any]:
    """Return an already authorized master-data Smart Select result from Redis when available."""
    return search_select(
        doctype=doctype,
        query=query,
        filters={key: list(values) for key, values in filters},
        limit=limit,
        company_scope=set(company_scope),
    )


def _require_flow_company_access(payload: dict[str, Any], action: str = "crear") -> None:
    """Authorize document-flow mutations against the source document company.

    Algunos destinos, como ``payment_entry``, identifican sus facturas en las
    líneas de conciliación y no en la cabecera; en ese caso la autorización se
    resuelve por cada línea en ``_require_flow_source_lines_access``.
    """
    source_type = normalize_doctype(str(payload.get("source_document_type") or payload.get("source_type") or ""))
    source_id = str(payload.get("source_document_id") or payload.get("source_id") or "")
    if not source_type or not source_id:
        target_type = normalize_doctype(str(payload.get("target_document_type") or payload.get("target_type") or ""))
        if target_type == "payment_entry":
            return
        abort(404)
    source = get_document(source_type, source_id)
    if not source or not document_matches_type(source_type, source):
        abort(404)
    module = _module_for_document_type(source_type)
    if module:
        if source_type in {"purchase_order", "purchase_receipt", "delivery_note"} and action == "consultar":
            exige_acceso_compania_cualquiera(
                _document_read_access_modules(source_type), getattr(source, "company", None), action
            )
        else:
            exige_acceso_compania(module, getattr(source, "company", None), action)


def _module_for_document_type(document_type: str) -> str | None:
    """Map a document-flow type to its operational ACL module."""
    module = {
        "sales_request": "sales",
        "sales_quotation": "sales",
        "sales_order": "sales",
        "delivery_note": "inventory",
        "sales_invoice": "sales",
        "purchase_request": "purchases",
        "purchase_quotation": "purchases",
        "supplier_quotation": "purchases",
        "purchase_order": "purchases",
        "purchase_receipt": "inventory",
        "purchase_invoice": "purchases",
        "import_landed_cost": "purchases",
        "stock_entry": "inventory",
        "journal_entry": "accounting",
        "payment_entry": "cash",
    }.get(document_type)
    if module:
        return module
    document_type_spec = DOCUMENT_TYPES.get(document_type)
    return document_type_spec.permission_module if document_type_spec else None


def _document_read_access_modules(document_type: str) -> tuple[str, ...]:
    """Return all operational modules allowed to read a source document."""
    if document_type == "delivery_note":
        return ("sales", "inventory")
    if document_type in {"purchase_order", "purchase_receipt"}:
        return ("purchases", "inventory")
    module = _module_for_document_type(document_type)
    return (module,) if module else ()


def _puede_leer_documento_compania(document_type: str, company: str | None) -> bool:
    """Apply the same module alternatives to source lists as detail reads."""
    modules = _document_read_access_modules(document_type)
    return bool(modules) and any(_puede_consultar_modulo_compania(module, company) for module in modules)


def _require_flow_target_access(payload: dict[str, Any], action: str = "crear") -> None:
    """Autoriza la compañía destino de un documento destino genérico.

    La guardia de la cabecera fuente no concede permiso para operar la
    compañía en la que se materializará el documento destino.
    """
    target_type = normalize_doctype(str(payload.get("target_document_type") or payload.get("target_type") or ""))
    company = str(payload.get("company") or payload.get("company_id") or "")
    module = _module_for_document_type(target_type)
    if not module or not company:
        # #2056: sin un destino registrado y una compañía no se puede autorizar
        # ni consultar la fuente; rechazar antes evita distinguir una fuente
        # existente de otra, incluso si el destino es desconocido o vacío.
        abort(400)
    exige_acceso_compania(module, company, action)


_PAYMENT_REFERENCE_TYPES = frozenset(
    {
        "purchase_invoice",
        "purchase_credit_note",
        "purchase_debit_note",
        "sales_invoice",
        "sales_credit_note",
        "sales_debit_note",
        "sales_return",
    }
)


def _require_flow_source_lines_access(payload: dict[str, Any], action: str = "crear") -> None:
    """Autoriza el documento fuente real de cada línea seleccionada.

    El destino se construye desde las líneas, no desde la cabecera del
    payload, y cada línea puede referenciar un documento distinto: se valida
    la pertenencia a compañía del documento padre real de la línea física.
    """
    target_type = normalize_doctype(str(payload.get("target_document_type") or payload.get("target_type") or ""))
    # En un pago destino, Caja y Bancos es el módulo responsable: basta con que
    # el documento fuente pertenezca a una compañía concedida. La proyección
    # operativa no concede acceso a la factura completa (#1405).
    source_action: str | None = None if target_type == "payment_entry" else action
    lines = payload.get("lines") or []
    if not isinstance(lines, list) or any(not isinstance(selected, dict) for selected in lines):
        abort(400)
    for selected in lines:
        source_type = normalize_doctype(str(selected.get("source_document_type") or selected.get("source_type") or ""))
        item_id = str(selected.get("source_row_id") or selected.get("source_item_id") or "")
        document_id = str(selected.get("source_document_id") or selected.get("source_id") or "")
        if not item_id:
            _require_payment_reference_access(target_type, source_type, document_id, source_action)
            continue
        _require_source_item_access(source_type, item_id, document_id, source_action)


def _require_source_company(company: str) -> None:
    """Exige una compañía concedida sin evaluar permisos del módulo comercial."""
    from cacao_accounting.company_context import explicit_company_grants
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        return
    if str(company) not in explicit_company_grants():
        abort(403)


def _require_payment_reference_access(
    target_type: str,
    source_type: str,
    document_id: str,
    action: str | None,
) -> None:
    """Autoriza una línea de pago que referencia una factura completa."""
    if target_type != "payment_entry":
        return
    if source_type not in _PAYMENT_REFERENCE_TYPES or not document_id:
        abort(400)
    document = get_document(source_type, document_id)
    if document is None or not document_matches_type(source_type, document):
        abort(404)
    company = getattr(document, "company", None) or getattr(document, "entity", None)
    if not company:
        abort(404)
    module = _module_for_document_type(source_type)
    if action is None:
        _require_source_company(company)
    elif module:
        exige_acceso_compania(module, company, action)


def _require_source_item_access(
    source_type: str,
    item_id: str,
    document_id: str,
    action: str | None,
) -> None:
    """Autoriza una línea que referencia un ítem de documento concreto."""
    if not source_type:
        abort(400)
    source_item = get_document_item(source_type, item_id)
    if not source_item:
        abort(404)
    source_spec = get_document_type(source_type)
    parent_id = str(getattr(source_item, source_spec.parent_field))
    if document_id and document_id != parent_id:
        abort(400)
    company = get_document_company(source_type, parent_id)
    if not company:
        abort(404)
    module = _module_for_document_type(source_type)
    if action is None:
        _require_source_company(company)
    elif module:
        exige_acceso_compania(module, company, action)


# #997: las claves son los perfiles fiscales resueltos, no los alias de
# entrada. Todos los perfiles aceptados por `get_fiscal_document_profile`
# deben tener política explícita; un perfil sin política no continúa.
_FISCAL_PREVIEW_MODULES = {
    "sales_request": "sales",
    "sales_order": "sales",
    "delivery_note": "inventory",
    "sales_invoice": "sales",
    "sales_credit_note": "sales",
    "sales_return": "sales",
    "purchase_request": "purchases",
    "purchase_order": "purchases",
    "purchase_receipt": "inventory",
    "purchase_invoice": "purchases",
    "purchase_credit_note": "purchases",
    "import_landed_cost": "purchases",
    "stock_entry": "inventory",
    "payment_entry": "cash",
    "collection_entry": "cash",
    "bank_debit_note": "cash",
    "bank_credit_note": "cash",
    "bank_transfer": "cash",
}

_FISCAL_PREVIEW_SHARED_MODULES = {
    "delivery_note": ("sales", "inventory"),
    "purchase_order": ("purchases", "inventory"),
    "purchase_receipt": ("purchases", "inventory"),
}


def _require_fiscal_preview_company_access(payload: dict[str, Any]) -> None:
    """Require access to the company whose persisted fiscal rules are previewed."""
    company = str(payload.get("company") or "").strip()
    if not company:
        # La ausencia de compañía la reporta el servicio con su propio mensaje.
        return
    document_type = str(payload.get("document_type") or "").strip()
    payment_type = str(payload.get("payment_type") or "").strip()
    try:
        profile = get_fiscal_document_profile(document_type, payment_type)
    except ValueError:
        # El tipo no soportado se responde como error de validación en la
        # vista; aquí no hay compañía cuyas reglas se puedan exponer.
        return
    profile_type = profile.document_type
    shared_modules = _FISCAL_PREVIEW_SHARED_MODULES.get(profile_type)
    if shared_modules:
        exige_acceso_compania_cualquiera(shared_modules, company, "consultar")
        return
    module = _FISCAL_PREVIEW_MODULES.get(profile_type)
    if module is None:
        # Fail closed: un perfil aceptado sin política de compañía no expone
        # reglas fiscales.
        abort(403)
    exige_acceso_compania(module, company, "consultar")


@api.route("/api/sales/catalog-price")
@login_required
def api_sales_catalog_price():
    """Return the effective sales-list price for a prospective document line."""
    company = request.args.get("company") or ""
    customer_id = request.args.get("customer_id") or None
    item_code = request.args.get("item_code") or ""
    uom = request.args.get("uom") or None
    transaction_currency = request.args.get("currency") or request.args.get("transaction_currency") or None
    try:
        qty = Decimal(str(request.args.get("qty") or "1"))
        pricing_date = date.fromisoformat(request.args.get("posting_date") or date.today().isoformat())
    except (ValueError, InvalidOperation):
        abort(400)
    if not company or not item_code or not transaction_currency or not qty.is_finite() or qty <= 0:
        abort(400)
    exige_acceso_compania("sales", company, "consultar")
    try:
        resolved = resolve_sales_catalog_price(company, customer_id, item_code, qty, uom, pricing_date, transaction_currency)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    if resolved is None:
        return jsonify(
            {
                "price": None,
                "price_list_id": None,
                "price_list_name": None,
                "price_list_currency": None,
                "transaction_currency": transaction_currency,
                "exchange_rate": None,
            }
        )
    return jsonify(
        {
            "price": str(resolved.price),
            "price_list_id": resolved.price_list.id,
            "price_list_name": resolved.price_list.name,
            "price_list_currency": resolved.price_list_currency,
            "transaction_currency": resolved.transaction_currency,
            "exchange_rate": str(resolved.exchange_rate),
        }
    )


def _require_document_read_access(document_type: str, document_id: str) -> Any:
    """Load a document and enforce its company-scoped read permission."""
    normalized_type = normalize_doctype(document_type)
    try:
        document = get_document(normalized_type, document_id)
    except (KeyError, ValueError):
        abort(400)
    if not document:
        abort(404)
    # #998: un alias de nota no debe servir una factura común del mismo modelo.
    if not document_matches_type(normalized_type, document):
        abort(404)
    module = _module_for_document_type(normalized_type)
    if module:
        company = getattr(document, "company", None) or getattr(document, "entity", None)
        if normalized_type in {"purchase_order", "purchase_receipt", "delivery_note"}:
            exige_acceso_compania_cualquiera(_document_read_access_modules(normalized_type), company, "consultar")
        else:
            exige_acceso_compania(module, company, "consultar")
    return document


def _require_document_send_access(document_type: str, document_id: str) -> Any:
    """Load a document and require company-scoped authorization to send email."""
    normalized_type = normalize_doctype(document_type)
    try:
        document = get_document(normalized_type, document_id)
    except (KeyError, ValueError):
        abort(400)
    if not document:
        abort(404)
    if not document_matches_type(normalized_type, document):
        abort(404)

    module = _module_for_document_type(normalized_type)
    if module:
        if normalized_type in {"purchase_order", "purchase_receipt", "delivery_note"}:
            access_modules = ("sales", "inventory") if normalized_type == "delivery_note" else ("purchases", "inventory")
            exige_acceso_compania_cualquiera(access_modules, getattr(document, "company", None), "autorizar")
        else:
            exige_acceso_compania(module, getattr(document, "company", None), "autorizar")
    return document


def _require_attachment_master_access(normalized_type: str, reference_id: str, action: str) -> bool:
    """Authorize access to master entities (e.g. supplier, customer).

    Refleja la política de #1284: el adjunto es visible para las compañías en
    las que el tercero está activo, respetando los permisos del usuario. Un
    tercero inactivo, sin activación en una compañía habilitada o sin vínculo
    con ella no expone adjuntos, ni siquiera para un administrador.
    """
    master_module = ATTACHMENT_MASTER_MODULES.get(normalized_type)
    if not master_module:
        return False
    party = database.session.get(Party, reference_id)
    if party is None:
        abort(404)
    if not party.is_active:
        abort(403)
    companies = (
        database.session.execute(
            database.select(CompanyParty.company)
            .join(Entity, Entity.code == CompanyParty.company)
            .where(
                CompanyParty.party_id == reference_id,
                CompanyParty.is_active.is_(True),
                Entity.enabled.is_(True),
            )
        )
        .scalars()
        .all()
    )
    if not companies:
        abort(403)
    for company in companies:
        try:
            exige_acceso_compania(master_module, company, action)
            return True
        except HTTPException as exc:
            if exc.code != 403:
                raise
    abort(403)


def _require_attachment_reference_access(reference_type: str, reference_id: str, action: str = "consultar") -> None:
    """Authorize access to an attachment reference before touching its file."""
    normalized_type = normalize_doctype(reference_type)
    if _require_attachment_master_access(normalized_type, reference_id, action):
        return

    try:
        document = get_document(normalized_type, reference_id)
    except (KeyError, ValueError):
        abort(400)
    if not document:
        abort(404)
    if not document_matches_type(normalized_type, document):
        abort(404)

    if action == "editar" and not document_allows_attachment_edit(document):
        abort(403)

    module = _module_for_document_type(normalized_type)
    if not module:
        abort(400)
    exige_acceso_compania(module, getattr(document, "company", None), action)


_UNSAFE_REDIRECT_CHARS = ("\n", "\r", "\t", "\\")


def _is_safe_internal_path(path: str) -> bool:
    """Valida que una ruta sea interna y no habilite redirecciones abiertas.

    Rechaza rutas relativas a la autoridad (``//host``), secuencias con
    backslashes o caracteres de control, y cualquier valor que no sea una
    ruta absoluta simple del propio sitio.
    """
    if not path.startswith("/") or path.startswith("//"):
        return False
    return not any(character in path for character in _UNSAFE_REDIRECT_CHARS)


def _is_registered_internal_url(path: str) -> bool:
    """Verifica que la ruta resuelva a una regla (endpoint) registrada.

    Impide que un ``return_url`` apunte a rutas arbitrarias: solo se aceptan
    destinos que existan en el enrutador de la aplicación.
    """
    adapter = current_app.url_map.bind("localhost")
    for method in ("GET", "POST"):
        try:
            adapter.match(path, method=method)
            return True
        except RequestRedirect:
            return True
        except HTTPException:
            continue
    return False


def _validated_internal_target(candidate: str | None) -> str | None:
    """Convierte un candidato en ruta interna validada, o ``None`` si no es válido."""
    value = str(candidate or "").strip()
    if not value or any(character in value for character in _UNSAFE_REDIRECT_CHARS):
        return None
    parsed = urlparse(value)
    path = unquote(parsed.path)
    if not _is_safe_internal_path(path) or not _is_registered_internal_url(path):
        return None
    return f"{path}?{parsed.query}" if parsed.query else path


def _browser_return_target() -> str | None:
    """Devuelve una URL interna válida para volver tras un POST de formulario.

    Prioriza un ``return_url`` explícito enviado por el formulario y, en su
    defecto, la ruta del encabezado Referer. Solo se aceptan rutas internas
    registradas en la aplicación, descartando host, esquema y variantes
    protocol-relative para evitar redirecciones abiertas y funcionar detrás de
    proxies donde el host del Referer difiere del de la petición.
    """
    for candidate in (request.form.get("return_url"), request.referrer):
        target = _validated_internal_target(candidate)
        if target:
            return target
    return None


def _wants_form_redirect() -> bool:
    """Indica si el POST proviene de un formulario de navegador (no de una API JSON)."""
    return bool(request.form) and bool(request.referrer or request.form.get("return_url"))


def _redirect_after_form_post(default_endpoint: str = HOME_ENDPOINT):
    """Redirige un POST de formulario de vuelta a su origen, con fallback seguro."""
    target = _browser_return_target()
    if target:
        return redirect(target)
    return redirect(url_for(default_endpoint))


def _require_attachment_file_access(file_id: str, action: str = "consultar") -> FileAttachment:
    """Authorize at least one reference linked to an attachment file."""
    links = database.session.execute(database.select(FileAttachment).where(FileAttachment.file_id == file_id)).scalars().all()
    if not links:
        abort(404)
    for link in links:
        try:
            _require_attachment_reference_access(link.reference_type, link.reference_id, action)
            return link
        except HTTPException as exc:
            if exc.code != 403:
                raise
    abort(403)


def _require_inventory_image_access(action: str = "consultar") -> None:
    """Require inventory permission for product-image access.

    Las imágenes pertenecen al artículo global y se comparten entre compañías
    (#1376), por lo que no se exige acceso a una compañía concreta (#1301).
    Las mutaciones (subir/borrar) requieren el permiso ``editar`` del módulo
    Inventario; la lectura requiere ``consultar``, igual que la vista de
    detalle del artículo.
    """
    module_id = obtener_id_modulo_por_nombre("inventory")
    permisos = Permisos(modulo=module_id, usuario=current_user.id)
    permission = {"consultar": "consultar", "editar": "editar"}[action]
    if not getattr(permisos, permission, False):
        abort(403)


def _token_unauthorized_response(message: str) -> tuple[dict[str, str | None], int]:
    """Return the standard response for a rejected API credential."""
    return {"message": message, "data": None, "error": "Unauthorized"}, 401


def _identity_for_api_token(token: str):
    """Return the active user whose persisted token and version match the JWT."""
    try:
        data = decode(token, current_app.config["SECRET_KEY"], algorithms=["HS256"])
    except PyJWTError:
        return None
    if not isinstance(data, dict):
        return None

    user_id = data.get("user_id")
    if not isinstance(user_id, str) or not user_id:
        return None

    from cacao_accounting.database import User, database

    identidad = database.session.get(User, user_id)
    if not identidad or not identidad.active:
        return None
    # La credencial de integración y el JWT del navegador tienen huellas
    # separadas: iniciar sesión en otro dispositivo no invalida la integración
    # y revocar la integración no cierra la sesión web (#2285).
    from cacao_accounting.auth.helpers import TOKEN_USE_API_CREDENTIAL

    if data.get("token_use") == TOKEN_USE_API_CREDENTIAL:
        if not identidad.api_credential_matches(token):
            return None
    elif not identidad.token_matches(token):
        return None
    # #1355: no se aceptan JWT legacy sin la claim de versión; de otro modo un
    # token anterior a la revocación seguiría coincidiendo con auth_version 0.
    if "auth_version" not in data or data["auth_version"] != identidad.auth_version:
        return None
    return identidad


def token_requerido(f):  # pragma: no cover
    """Decorador para proteger el acceso a la API vía tokens."""

    @wraps(f)
    def wrapper(*args, **kwds):
        """Protege la API con un token."""
        token = None

        authorization = request.headers.get("Authorization")
        if authorization:
            parts = authorization.split(" ")
            if len(parts) > 1:
                token = parts[1]

        if not token:
            return _token_unauthorized_response("Authentication Token is missing!")

        try:
            identidad = _identity_for_api_token(token)
        except KeyError:
            current_app.logger.exception("API token authentication configuration is incomplete")
            return {
                "message": "Something went wrong",
                "data": None,
                "error": "Internal Server Error",
            }, 500
        if identidad is None:
            return _token_unauthorized_response("Invalid or expired Authentication token!")

        from flask_login import login_user

        if not current_user or not current_user.is_authenticated:
            # El usuario pudo ser deshabilitado entre el login web y la
            # llamada al API: sin sesión válida la vista no se ejecuta.
            if not login_user(identidad, remember=False, force=False):
                return _token_unauthorized_response("Invalid or expired Authentication token!")

        return f(*args, **kwds)

    return wrapper


@api.route("/api/test")
@token_requerido
def test_appy():
    """Vista de prueba para probar el API."""
    responde_data = {
        "Response": "Holis",
    }

    return jsonify(responde_data)


def _search_select_request_values() -> tuple[str, str, str | None, dict[str, list[str]], str | None, str | None]:
    """Extract and normalize the Smart Select request fields."""
    doctype = request.args.get("doctype", "").strip()
    query = request.args.get("q", "").strip()
    raw_limit = request.args.get("limit")
    scope_module = request.args.get("company_scope_module")
    scope_action = request.args.get("company_scope_action")
    reserved_params = {"doctype", "q", "limit", "company_scope_module", "company_scope_action"}
    filters = {
        key: request.args.getlist(key) for key in request.args if key not in reserved_params and request.args.getlist(key)
    }
    return doctype, query, raw_limit, filters, scope_module, scope_action


def _restrict_company_scope_for_action(
    doctype: str, company_scope: set[str], scope_module: str | None, scope_action: str | None
) -> set[str]:
    """Restrict company suggestions to the action that owns the form."""
    if scope_module is None and scope_action is None:
        return company_scope
    if doctype != "company" or scope_module not in {"sales", "purchases"} or scope_action not in {"crear", "editar"}:
        abort(400)
    allowed_companies = set(companias_autorizadas_por_accion(scope_module, scope_action))
    if not allowed_companies:
        abort(403)
    return company_scope & allowed_companies


def _require_search_select_company_access(filters: dict[str, list[str]]) -> None:
    """Reject explicit company filters outside the current user's RBAC scope.

    En Cloud el alcance es la concesión explícita por compañía, la misma que
    aplica el filtrado posterior. Aceptar aquí una compañía sin concesión
    devolvería un catálogo vacío en lugar del 403 esperado (#2198).
    """
    requested_companies = {str(value) for value in filters.get("company", []) if str(value).strip()}
    if not requested_companies:
        return
    companies = (
        database.session.execute(
            database.select(Entity).where(Entity.code.in_(requested_companies) | Entity.id.in_(requested_companies))
        )
        .scalars()
        .all()
    )
    all_known = all(
        any(str(company.code) == value or str(company.id) == value for company in companies) for value in requested_companies
    )
    if not all_known:
        abort(403)
    if not is_desktop_mode():
        granted = explicit_company_grants()
        if any(str(company.code) not in granted for company in companies):
            abort(403)
        return
    if any(not user_can_access_company(current_user, company) for company in companies):
        abort(403)


def _search_select_company_scope(doctype: str, filters: dict[str, list[str]]) -> set[str]:
    """Build the current user's authorized company scope for the requested catalog."""
    if not is_desktop_mode():
        granted_company_scope = explicit_company_grants()
        return _filter_company_scope_for_catalog(granted_company_scope, doctype, filters)

    scope_entities = database.select(Entity)
    if getattr(current_user, "classification", None) != "admin":
        scope_entities = scope_entities.where(Entity.enabled.is_(True))
    company_scope: set[str] = {
        str(company.code)
        for company in database.session.execute(scope_entities).scalars()
        if user_can_access_company(current_user, company)
    }
    return _filter_company_scope_for_catalog(company_scope, doctype, filters)


def _filter_company_scope_for_catalog(company_scope: set[str], doctype: str, filters: dict[str, list[str]]) -> set[str]:
    """Remove inactive companies unless an administrator explicitly includes them."""
    if doctype != "company":
        return company_scope
    include_inactive = any(
        value.strip().lower() in {"1", "true", "yes", "on"} for value in filters.get("include_inactive", [])
    )
    entity_query = database.select(Entity)
    if not include_inactive or getattr(current_user, "classification", None) != "admin":
        entity_query = entity_query.where(Entity.enabled.is_(True))
    visible_codes = {str(company.code) for company in database.session.execute(entity_query).scalars().all()}
    return company_scope & visible_codes


def _search_select_payload(
    doctype: str, query: str, filters: dict[str, list[str]], raw_limit: str | None, company_scope: set[str]
) -> dict[str, Any]:
    """Run the selected catalog query, using the user-scoped cache where applicable."""
    limit = int(raw_limit) if raw_limit else None
    if doctype in _CACHEABLE_SMART_SELECT_DOCTYPES:
        return _cached_master_data_search(doctype, query, _freeze_search_filters(filters), limit, tuple(sorted(company_scope)))
    return search_select(doctype=doctype, query=query, filters=filters, limit=limit, company_scope=company_scope)


_SEARCH_SELECT_MODULE: dict[str, Any] = {
    "account": ("accounting", "cash", "purchases"),
    "account_id": "accounting",
    "account_code": "accounting",
    "book": "accounting",
    "book_id": "accounting",
    "accounting_period": "accounting",
    # El selector de período de los listados operativos (#2142) consume este
    # doctype vía /api/search-select: lo conceden la contabilidad y los módulos
    # cuyos listados muestran el picker (ventas, compras, inventario y caja),
    # siempre con la compañía dentro del alcance del usuario. El resto de
    # catálogos contables conserva a la contabilidad como dueño exclusivo.
    "accounting_period_id": ("accounting", "sales", "purchases", "inventory", "cash"),
    "fiscal_year_id": "accounting",
    "budget": "accounting",
    "tax_template": "accounting",
    "tax_rule": "accounting",
    "naming_series": ("accounting", "inventory", "cash"),
    "voucher_type": "accounting",
    "document_no": "accounting",
    "external_counter": ("accounting", "cash"),
    "cost_center": ("accounting", "cash"),
    "cost_center_id": "accounting",
    "dimension_value": "accounting",
    "unit": "accounting",
    "unit_id": "accounting",
    "business_unit": "accounting",
    "business_unit_id": "accounting",
    "project": "accounting",
    "project_id": "accounting",
    "bank_account": "cash",
    "bank": "cash",
    "petty_cash": "cash",
    "customer": "sales",
    "supplier": "purchases",
    "purchase_order": "purchases",
    # Catálogos compartidos de terceros/precios: cualquiera de los módulos
    # comerciales que los usan concede la consulta.
    "party": ("sales", "purchases", "inventory", "cash"),
    "party_group": ("sales", "purchases"),
    "customer_group": ("sales", "purchases"),
    "supplier_group": ("sales", "purchases"),
    "price_list": ("sales", "purchases"),
    "payment_terms": ("sales", "purchases"),
    # Catálogos de ítems y medidas usados por compras, ventas e inventario.
    "item": ("sales", "purchases", "inventory"),
    "batch": ("sales", "purchases", "inventory"),
    "item_category": ("sales", "purchases", "inventory"),
    "warehouse": ("sales", "purchases", "inventory"),
    # Catálogos generales sin módulo dueño: su alcance lo maneja la compañía.
    "company": None,
    "currency": None,
    "uom": None,
    "user": None,
}


def _puede_consultar_modulo_compania(modulo: str, company: str | None) -> bool:
    """Verificación no abortante de consulta por módulo y compañía."""
    try:
        autenticado = bool(current_user and current_user.is_authenticated)
    except Exception:
        autenticado = False
    if not autenticado:
        return False
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre(modulo), usuario=current_user.id)
    if not permisos.consultar:
        return False
    if company is None:
        # Sin compañía explícita el alcance posterior puede ser vacío; no se
        # convierte la ausencia de concesiones en acceso a todos los tenants.
        return True
    return bool(permisos.tiene_acceso_compania(company))


def _company_code_for_permission(company: str | None) -> str | None:
    """Resuelve el código de compañía cuando el cliente envía el ULID.

    ``_require_search_select_company_access`` acepta código o ID; el permiso
    del módulo se evalúa siempre por código para no rechazar un filtro legítimo
    enviado con el identificador (feedback QA1 #1327).
    """
    if not company:
        return company
    entity = database.session.execute(
        database.select(Entity.code).where((Entity.code == company) | (Entity.id == company))
    ).scalar_one_or_none()
    return str(entity) if entity else company


def _catalogo_permitido(doctype: str, company: str | None) -> bool:
    """Exige el permiso de consulta del módulo dueño de los datos del catálogo."""
    dueno = _SEARCH_SELECT_MODULE.get(doctype)
    if dueno is None:
        return True
    company_code = _company_code_for_permission(company)
    if isinstance(dueno, str):
        return _puede_consultar_modulo_compania(dueno, company_code)
    return any(_puede_consultar_modulo_compania(modulo, company_code) for modulo in dueno)


@api.route("/api/search-select")
@login_required
def api_search_select():
    """Devuelve opciones para campos de seleccion asistida."""
    doctype, query, raw_limit, filters, scope_module, scope_action = _search_select_request_values()
    _require_search_select_company_access(filters)
    company_scope = _search_select_company_scope(doctype, filters)
    company_scope = _restrict_company_scope_for_action(doctype, company_scope, scope_module, scope_action)
    if not all(_catalogo_permitido(doctype, company) for company in (filters.get("company") or [None])):
        return jsonify({"error": _("No se encuentra autorizado para consultar este catálogo.")}), 403
    try:
        payload = _search_select_payload(doctype, query, filters, raw_limit, company_scope)
    except SearchSelectError as exc:
        return jsonify({"error": _(str(exc)), "message": _(str(exc))}), exc.status_code
    except ValueError as exc:
        return jsonify({"error": _("Parametro inválido."), "message": str(exc)}), 400
    return jsonify(payload)


@api.route("/api/fiscal/preview", methods=["POST"])
@login_required
def api_fiscal_preview():
    """Devuelve preview fiscal unificado para formularios del MVP."""
    payload = request.get_json(silent=True) or {}
    _require_fiscal_preview_company_access(payload)
    try:
        result = fiscal_preview(payload)
    except ValueError as exc:
        current_app.logger.warning("Fiscal preview validation error: %s", str(exc))
        return jsonify({"error": _("No se pudo calcular el preview fiscal."), "message": _("Revise los datos enviados.")}), 400
    if result.get("errors"):
        return jsonify(result), 422
    return jsonify(result)


@api.route("/api/documents/<document_type>/<document_id>/email-info")
@login_required
def api_document_email_info(document_type: str, document_id: str):
    """Devuelve la información predeterminada para redactar el correo de un documento."""
    from cacao_accounting.messaging.email import can_send_transaction_emails, get_document_default_recipient_email

    if not can_send_transaction_emails():
        return jsonify({"enabled": False, "error": _("El envío de correos no está disponible.")}), 403

    doc = _require_document_read_access(document_type, document_id)
    default_recipient = get_document_default_recipient_email(document_type, document_id)
    doc_no = getattr(doc, "document_no", None) or document_id
    company = getattr(doc, "company", None) or ""

    return jsonify(
        {
            "enabled": True,
            "default_recipient": default_recipient,
            "document_no": doc_no,
            "subject": _("Notificación de documento #{document_no}").format(document_no=doc_no),
            "body": _(
                "Estimado(a),\n\nLe compartimos la información correspondiente "
                "al documento #{document_no}.\n\nSaludos cordiales,\n{company}"
            ).format(document_no=doc_no, company=company),
        }
    )


def _document_email_recipients(payload: dict[str, Any]) -> list[str]:
    """Normaliza destinatarios enviados como lista o como texto separado por coma/punto y coma."""
    import re

    raw_recipients = payload.get("recipients") or payload.get("recipient") or ""
    if isinstance(raw_recipients, list):
        return [str(recipient).strip() for recipient in raw_recipients if str(recipient).strip()]
    return [recipient.strip() for recipient in re.split(r"[,;]", str(raw_recipients)) if recipient.strip()]


def _send_document_emails(
    document_type: str,
    document_id: str,
    recipients: list[str],
    subject: str,
    body: str,
    *,
    is_html: bool = False,
) -> tuple[list[str], list[str], list[str]]:
    """Envía cada destinatario y persiste su resultado independiente en la cola."""
    from cacao_accounting.database import EmailQueue
    from cacao_accounting.messaging.email import deliver_email_queue_item

    sent_recipients: list[str] = []
    newly_sent_recipients: list[str] = []
    errors: list[str] = []
    for to_email in recipients:
        queue_item = EmailQueue(
            document_type=document_type,
            document_id=document_id,
            recipient=to_email,
            subject=subject,
            body=body,
            is_html=is_html,
            status="pending",
            attempts=1,
        )
        database.session.add(queue_item)
        database.session.flush()
        # La fila queda durable antes de invocar SMTP: si el commit posterior
        # falla tras la aceptación del correo, se conserva evidencia para
        # reconciliar y no se reenvía a ciegas.
        database.session.commit()
        try:
            result, delivered = deliver_email_queue_item(queue_item.id, retry=False)
            if result.status == "sent":
                sent_recipients.append(to_email)
                if delivered:
                    newly_sent_recipients.append(to_email)
        except Exception as exc:
            errors.append(f"{to_email}: {exc}")
    return sent_recipients, newly_sent_recipients, errors


@api.route("/api/documents/<document_type>/<document_id>/email", methods=["POST"])
@login_required
def api_document_send_email(document_type: str, document_id: str):
    """Envía una notificación por correo electrónico para un documento operativo."""
    from cacao_accounting.messaging.email import can_send_transaction_emails
    from cacao_accounting.audit_trail_service import log_email_sent

    if not can_send_transaction_emails():
        return jsonify({"error": _("El envío de correos electrónicos no está habilitado o no está configurado.")}), 403

    doc = _require_document_send_access(document_type, document_id)

    payload = request.get_json(silent=True) or request.form.to_dict()
    recipient_list = _document_email_recipients(payload)

    if not recipient_list:
        return jsonify({"error": _("Debe especificar al menos un destinatario válido.")}), 400

    doc_no = getattr(doc, "document_no", None) or document_id
    company = getattr(doc, "company", None) or ""
    subject = str(payload.get("subject") or "").strip() or _("Notificación de documento #{document_no}").format(
        document_no=doc_no
    )
    body = str(payload.get("body") or payload.get("message") or "").strip() or _(
        "Estimado(a),\n\nSe le notifica la emisión del documento #{document_no}.\n\nAtentamente,\n{company}"
    ).format(document_no=doc_no, company=company)
    sent_recipients, newly_sent_recipients, errors = _send_document_emails(
        document_type, document_id, recipient_list, subject, body
    )

    if newly_sent_recipients:
        recipients_str = ", ".join(newly_sent_recipients)
        log_email_sent(
            doc,
            recipients=recipients_str,
            subject=subject,
            comment=f"correo enviado exitosamente a {recipients_str}",
        )
        database.session.commit()

    if sent_recipients:
        if errors:
            return (
                jsonify(
                    {
                        "success": False,
                        "partial": True,
                        "message": _("El correo se envió parcialmente."),
                        "sent_count": len(sent_recipients),
                        "recipients": sent_recipients,
                        "errors": errors,
                    }
                ),
                207,
            )
        return jsonify(
            {
                "success": True,
                "message": _("Correo enviado exitosamente."),
                "sent_count": len(sent_recipients),
                "recipients": sent_recipients,
            }
        )
    else:
        database.session.commit()
        error_msg = "; ".join(errors) if errors else _("No se pudo enviar el correo.")
        return jsonify({"error": error_msg}), 500


@api.route("/api/documents/<document_type>/<document_id>/comments", methods=["POST"])
@login_required
def api_document_comment(document_type: str, document_id: str):
    """Add a cloud-only comment to a document timeline."""
    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        entry = add_document_comment(
            document_type,
            document_id,
            str(payload.get("comment") or ""),
            str(current_user.id),
        )
    except CollaborationError as exc:
        abort_for_collaboration_error(exc)
    if _wants_form_redirect():
        return _redirect_after_form_post()
    return jsonify({"id": entry.id, "action": entry.action}), 201


@api.route("/api/documents/<document_type>/<document_id>/tasks", methods=["POST"])
@login_required
def api_document_task(document_type: str, document_id: str):
    """Create a cloud-only task attached to a document."""
    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        task = create_document_task(document_type, document_id, payload, str(current_user.id))
    except CollaborationError as exc:
        abort_for_collaboration_error(exc)
    if _wants_form_redirect():
        return _redirect_after_form_post()
    return jsonify({"id": task.id, "status": task.status}), 201


@api.route("/api/tasks/<task_id>/status", methods=["POST"])
@login_required
def api_task_status(task_id: str):
    """Update a cloud-only document task status."""
    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        task = update_task_status(task_id, str(payload.get("status") or ""), str(current_user.id))
    except CollaborationError as exc:
        abort_for_collaboration_error(exc)
    return jsonify({"id": task.id, "status": task.status})


@api.route("/tasks/my", methods=["GET", "POST"])
@login_required
def my_tasks():
    """Render the current user's cloud task inbox."""
    if is_desktop_mode():
        abort(403)
    if request.method == "POST":
        try:
            update_task_status(
                str(request.form.get("task_id") or ""),
                str(request.form.get("status") or ""),
                str(current_user.id),
            )
        except CollaborationError as exc:
            abort_for_collaboration_error(exc)

    status = request.args.get("status") or None
    priority = request.args.get("priority") or None
    company = request.args.get("company") or None
    due_date_from = _date_filter("due_date_from")
    due_date_to = _date_filter("due_date_to")
    tasks = list_user_tasks(
        str(current_user.id),
        status=status,
        priority=priority,
        due_date_from=due_date_from,
        due_date_to=due_date_to,
        company=company,
    )
    return render_template(
        "tasks/my.html",
        tasks=tasks,
        document_url=document_url,
        active_users=active_users(companies=authorized_company_codes()),
        open_task_count=open_task_count(str(current_user.id)),
        titulo=_("Mis tareas"),
    )


def _date_filter(name: str):
    value = request.args.get(name)
    if not value:
        return None
    from datetime import date

    try:
        return date.fromisoformat(value)
    except ValueError:
        abort(400)


@api.route("/api/attachments/<reference_type>/<reference_id>/upload", methods=["POST"])
@login_required
def api_upload_attachment(reference_type: str, reference_id: str):
    """Upload a file attachment for a document or master record (Cloud mode only)."""
    _require_attachment_reference_access(reference_type, reference_id, "editar")
    file = request.files.get("file") or request.files.get("attachment")
    remarks = request.form.get("remarks") or request.form.get("description")
    try:
        result = upload_attachment(
            reference_type,
            reference_id,
            file,
            user_id=str(current_user.id),
            remarks=remarks,
        )
    except AttachmentError as exc:
        if _wants_form_redirect():
            flash(str(exc), "danger")
            return _redirect_after_form_post()
        return jsonify({"error": str(exc)}), exc.status_code

    if _wants_form_redirect():
        flash(_("Archivo adjuntado exitosamente."), "success")
        return _redirect_after_form_post()

    return jsonify(result), 201


@api.route("/api/attachments/<reference_type>/<reference_id>", methods=["GET"])
@login_required
def api_list_attachments(reference_type: str, reference_id: str):
    """List attachments for a document or master record."""
    _require_attachment_reference_access(reference_type, reference_id)
    attachments = list_attachments(reference_type, reference_id)
    return jsonify(attachments)


@api.route("/api/attachments/cleanups/reconcile", methods=["POST"])
@login_required
def api_reconcile_attachment_cleanups():
    """Reintenta limpiezas físicas pendientes; operación exclusiva de administradores."""
    if getattr(current_user, "classification", None) != "admin":
        abort(403)
    try:
        result = reconcile_pending_attachment_cleanups(actor_id=str(current_user.id), limit=200)
    except AttachmentError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    return jsonify(result)


@api.route("/attachments/download/<file_id>", methods=["GET"])
@login_required
def api_download_attachment(file_id: str):
    """Download/serve an attached file with an audited delivery."""
    try:
        link = _require_attachment_file_access(file_id)
    except HTTPException:
        log_attachment_access_denied(file_id, action="download")
        raise
    try:
        file_rec, path = get_attachment_file(file_id)
        log_attachment_downloaded(file_rec, link.reference_type, link.reference_id)
        response = send_file(
            path,
            download_name=file_rec.file_name,
            mimetype=file_rec.mime_type or "application/octet-stream",
            as_attachment=True,
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except AttachmentError as exc:
        abort(exc.status_code)


@api.route("/api/attachments/<file_id>/delete", methods=["POST"])
@login_required
def api_delete_attachment(file_id: str):
    """Delete an attachment (Cloud mode only)."""
    payload = request.get_json(silent=True) or request.form.to_dict()
    ref_type = payload.get("reference_type") or request.args.get("reference_type") or ""
    ref_id = payload.get("reference_id") or request.args.get("reference_id") or ""
    try:
        _require_attachment_reference_access(ref_type, ref_id, "editar")
    except HTTPException:
        log_attachment_access_denied(file_id, reference_type=ref_type, reference_id=ref_id, action="delete")
        raise
    try:
        result = delete_attachment(file_id, ref_type, ref_id, user_id=str(current_user.id))
    except AttachmentError as exc:
        if _wants_form_redirect():
            flash(str(exc), "danger")
            return _redirect_after_form_post()
        return jsonify({"error": str(exc)}), exc.status_code

    if _wants_form_redirect():
        flash(_("Adjunto eliminado."), "info")
        if not result["file_removed"]:
            flash(_("El archivo f?sico qued? pendiente de limpieza."), "warning")
        return _redirect_after_form_post()

    safe = {k: v for k, v in result.items() if k != "pending_cleanup"}
    safe["pending_cleanup_count"] = len(result.get("pending_cleanup") or [])
    return jsonify({"success": result["deleted"], **safe})


@api.route("/api/attachments/<file_id>/metadata", methods=["PATCH", "POST"])
@login_required
def api_update_attachment_metadata(file_id: str):
    """Update editable attachment metadata with an audited change."""
    try:
        _require_attachment_file_access(file_id, "editar")
    except HTTPException:
        log_attachment_access_denied(file_id, action="update")
        raise
    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        result = update_attachment_metadata(
            file_id,
            remarks=payload.get("remarks"),
            file_name=payload.get("file_name"),
            user_id=str(current_user.id),
        )
    except AttachmentError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    return jsonify(result)


@api.route("/api/inventory/items/<item_id>/image", methods=["POST"])
@login_required
def api_upload_item_image(item_id: str):
    """Upload product image for an item (Cloud mode only)."""
    _require_inventory_image_access("editar")
    file = request.files.get("file") or request.files.get("product_image") or request.files.get("image")
    try:
        result = upload_item_image(item_id, file, user_id=str(current_user.id))
    except AttachmentError as exc:
        if _wants_form_redirect():
            flash(str(exc), "danger")
            return _redirect_after_form_post()
        return jsonify({"error": str(exc)}), exc.status_code

    if _wants_form_redirect():
        flash(_("Imagen del producto actualizada."), "success")
        return _redirect_after_form_post()

    return jsonify(result), 200


@api.route("/api/inventory/items/<item_id>/image", methods=["GET"])
@login_required
def api_get_item_image(item_id: str):
    """Serve product image of an inventory item."""
    _require_inventory_image_access("consultar")
    try:
        file_rec, path = get_item_image_file(item_id)
    except AttachmentError as exc:
        abort(exc.status_code)
    if not path or not file_rec:
        abort(404)
    mime_type = (file_rec.mime_type or "image/png").lower()
    if "svg" in mime_type:
        abort(400)
    response = send_file(
        path,
        mimetype=mime_type,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api.route("/api/inventory/items/<item_id>/image/delete", methods=["POST"])
@login_required
def api_delete_item_image(item_id: str):
    """Delete product image of an inventory item (Cloud mode only)."""
    _require_inventory_image_access("editar")
    try:
        delete_item_image(item_id, user_id=str(current_user.id))
    except AttachmentError as exc:
        if _wants_form_redirect():
            flash(str(exc), "danger")
            return _redirect_after_form_post()
        return jsonify({"error": str(exc)}), exc.status_code

    if _wants_form_redirect():
        flash(_("Imagen eliminada."), "info")
        return _redirect_after_form_post()

    return jsonify({"success": True})


@api.route("/api/buying/purchase-order/<order_id>/items")
@login_required
def api_purchase_order_items(order_id: str):
    """Devuelve las líneas de una orden de compra en formato JSON."""
    items = _source_items_or_abort("purchase_order", order_id)
    return jsonify({"order_id": order_id, "items": items})


@api.route("/api/sales/sales-order/<order_id>/items")
@login_required
def api_sales_order_items(order_id: str):
    """Devuelve las líneas de una orden de venta en formato JSON."""
    items = _source_items_or_abort("sales_order", order_id)
    return jsonify({"order_id": order_id, "items": items})


@api.route("/api/sales/sales-request/<request_id>/items")
@login_required
def api_sales_request_items(request_id: str):
    """Devuelve las líneas de un pedido de venta en formato JSON."""
    items = _source_items_or_abort("sales_request", request_id)
    return jsonify({"request_id": request_id, "items": items})


@api.route("/api/sales/sales-quotation/<quotation_id>/items")
@login_required
def api_sales_quotation_items(quotation_id: str):
    """Devuelve las líneas de una cotización de venta en formato JSON."""
    items = _source_items_or_abort("sales_quotation", quotation_id)
    return jsonify({"quotation_id": quotation_id, "items": items})


@api.route("/api/buying/purchase-receipt/<receipt_id>/items")
@login_required
def api_purchase_receipt_items(receipt_id: str):
    """Devuelve las líneas de una recepción de compra en formato JSON."""
    items = _source_items_or_abort("purchase_receipt", receipt_id)
    return jsonify({"receipt_id": receipt_id, "items": items})


@api.route("/api/sales/delivery-note/<note_id>/items")
@login_required
def api_delivery_note_items(note_id: str):
    """Devuelve las líneas de una nota de entrega en formato JSON."""
    items = _source_items_or_abort("delivery_note", note_id)
    return jsonify({"note_id": note_id, "items": items})


@api.route("/api/inventory/stock-entry/<entry_id>/items")
@login_required
def api_stock_entry_items(entry_id: str):
    """Devuelve las l??neas de un movimiento de inventario en formato JSON."""
    # #1894: reuse stock_entry->stock_entry must expose pending qty, not full source qty.
    items = _source_items_or_abort("stock_entry", entry_id, default_target_type="stock_entry")
    return jsonify({"entry_id": entry_id, "items": items})


@api.route("/api/buying/purchase-invoice/<invoice_id>/items")
@login_required
def api_purchase_invoice_items(invoice_id: str):
    """Devuelve las líneas de una factura de compra en formato JSON."""
    items = _source_items_or_abort("purchase_invoice", invoice_id)
    return jsonify({"invoice_id": invoice_id, "items": items})


@api.route("/api/sales/sales-invoice/<invoice_id>/items")
@login_required
def api_sales_invoice_items(invoice_id: str):
    """Devuelve las líneas de una factura de venta en formato JSON."""
    items = _source_items_or_abort("sales_invoice", invoice_id)
    return jsonify({"invoice_id": invoice_id, "items": items})


@api.route("/api/document-flow/items")
@login_required
def api_document_flow_items():
    """Devuelve lineas pendientes para uno o mas documentos origen."""
    target_type = request.args.get("target_type", "")
    sources = request.args.getlist("source")
    if not target_type or not sources:
        abort(400)
    for value in sources:
        # Cada documento origen se autoriza de forma independiente: la
        # petición puede mezclar orígenes y ninguno debe escapar al ACL.
        if ":" not in value:
            abort(400)
        source_type, source_id = value.split(":", 1)
        _require_document_read_access(source_type, source_id)
    try:
        items = get_document_flow_items(target_type, sources)
    except DocumentFlowError as exc:
        abort(exc.status_code)
    return jsonify({"target_type": target_type, "items": items})


@api.route("/api/document-flow/source-documents")
@login_required
def api_document_flow_source_documents():
    """Devuelve documentos fuente disponibles para un tipo destino."""
    target_type = request.args.get("target_document_type") or request.args.get("target_type") or ""
    company = request.args.get("company") or request.args.get("company_id")
    party_type = request.args.get("party_type")
    party_id = request.args.get("party_id") or request.args.get("party")
    source_type = request.args.get("source_type") or request.args.get("source_document_type")
    if not target_type or not company:
        abort(400)
    module = _module_for_document_type(normalize_doctype(target_type))
    if module:
        exige_acceso_compania(module, company, "consultar")
    try:
        sources = list_source_documents(
            target_type=target_type,
            company=company,
            party_type=party_type,
            party_id=party_id,
            source_type=source_type,
        )
    except (DocumentFlowError, KeyError):
        abort(400)
    # #1515: el acceso al módulo destino no concede consulta de los módulos
    # de los orígenes; cada fila de la lista se filtra por su módulo fuente
    # para que no se anuncie un origen cuyo detalle el usuario no puede pedir.
    fuentes_visibles = []
    for row in sources:
        tipo_fuente = str(row.get("source_type") or "")
        if _puede_leer_documento_compania(tipo_fuente, str(row.get("company") or "") or company):
            fuentes_visibles.append(row)
    return jsonify({"target_type": target_type, "source_documents": fuentes_visibles})


def _pending_lines_target_context() -> dict[str, Any]:
    """Parsea el contexto de destino enviado por el formulario abierto."""
    raw_target_context = request.args.get("target_context")
    if not raw_target_context:
        return {}
    try:
        parsed_context = json.loads(raw_target_context)
    except json.JSONDecodeError:
        abort(400)
    if not isinstance(parsed_context, dict):
        abort(400)
    return parsed_context


@api.route("/api/document-flow/pending-lines")
@login_required
def api_document_flow_pending_lines():
    """Devuelve lineas pendientes desde uno o varios documentos fuente."""
    source_type = request.args.get("source_document_type") or request.args.get("source_type") or ""
    target_type = request.args.get("target_document_type") or request.args.get("target_type") or ""
    source_ids = request.args.getlist("source_document_ids[]") or request.args.getlist("source_document_ids")
    source_ids = source_ids or request.args.getlist("source_id")
    company = request.args.get("company") or request.args.get("company_id")
    target_context = _pending_lines_target_context()
    if not source_type or not target_type or not source_ids or not company:
        abort(400)
    normalized_source_type = normalize_doctype(source_type)
    normalized_target_type = normalize_doctype(target_type)
    access_modules = _document_read_access_modules(normalized_source_type)
    if not access_modules:
        abort(400)
    logistics_projection = False
    for source_id in source_ids:
        source_document = _load_pending_line_source(normalized_source_type, source_id)
        source_company = getattr(source_document, "company", None)
        if not source_company:
            abort(403)
        if source_company != company:
            abort(409)
        logistics_projection = (
            _pending_line_projection_required(normalized_source_type, normalized_target_type, company) or logistics_projection
        )
    try:
        prepared = get_pending_lines(
            source_document_type=source_type,
            source_document_ids=source_ids,
            target_document_type=target_type,
            company=company,
            target_context=target_context,
            include_context=True,
        )
    except DocumentFlowError as exc:
        abort(exc.status_code)
    if isinstance(prepared, dict):
        lines = prepared.get("lines", [])
        header = prepared.get("header", {})
        conflicts = prepared.get("conflicts", [])
    else:
        lines = prepared
        header = {}
        conflicts = []
    if logistics_projection:
        lines = [_logistics_line_projection(line) for line in lines]
    return jsonify(
        {
            "target_type": target_type,
            "items": lines,
            "header": header,
            "conflicts": conflicts,
            "pricing_redacted": logistics_projection,
        }
    )


def _load_pending_line_source(document_type: str, document_id: str) -> Any:
    """Carga un documento origen para autorizar lineas sin abortar por modulo."""
    try:
        document = get_document(document_type, document_id)
    except (KeyError, ValueError):
        abort(400)
    if not document:
        abort(404)
    if not document_matches_type(document_type, document):
        abort(404)
    return document


def _pending_line_projection_required(source_type: str, target_type: str, company: str) -> bool:
    """Authorize pending-line reads and report whether prices must be projected out."""
    inventory_can_read = _puede_consultar_modulo_compania("inventory", company)
    if (
        _allows_logistics_receipt_projection(source_type, target_type)
        and inventory_can_read
        and not _puede_consultar_modulo_compania("purchases", company)
    ):
        return True
    if _puede_leer_documento_compania(source_type, company):
        return False
    # #1332/#1515: Inventario puede cargar líneas para entregas y
    # recepciones sin acceso de lectura al documento de compras/ventas;
    # recibe solo la proyección logística, sin precios ni importes.
    if _allows_logistics_delivery_projection(source_type, target_type) and inventory_can_read:
        return True
    abort(403)


def _allows_logistics_delivery_projection(source_type: str, target_type: str) -> bool:
    """Identifica el flujo de despacho con proyeccion logistica controlada."""
    return source_type == "sales_order" and target_type == "delivery_note"


def _allows_logistics_receipt_projection(source_type: str, target_type: str) -> bool:
    """Identifica la recepción de compras que necesita solo datos logísticos."""
    return target_type == "purchase_receipt" and source_type in {"purchase_order", "purchase_receipt"}


@api.route("/api/document-flow/pending-deliveries")
@login_required
def api_document_flow_pending_deliveries():
    """Proyecta pendientes logisticos de despacho para el modulo de Inventario.

    La ruta se autoriza con el permiso de Inventario y no exige permisos de
    Ventas: devuelve solo articulo, cantidad pendiente y UOM, sin precios,
    importes ni datos comerciales (#1332/#1515).
    """
    company = request.args.get("company") or request.args.get("company_id")
    if not company:
        abort(400)
    exige_acceso_compania("inventory", company, "consultar")
    try:
        lines = get_pending_delivery_logistics(company)
    except DocumentFlowError as exc:
        abort(exc.status_code)
    return jsonify({"company": company, "items": lines})


@api.route("/api/document-flow/payment-reference-candidates")
@login_required
def api_document_flow_payment_reference_candidates():
    """Devuelve documentos candidatos para referencias de Payment Entry."""
    company = request.args.get("company") or request.args.get("company_id") or ""
    party_type = request.args.get("party_type") or ""
    party_id = request.args.get("party_id") or request.args.get("party") or ""
    source_types = (
        request.args.getlist("source_type") or request.args.getlist("source_types[]") or request.args.getlist("source_types")
    )
    include_orders = (request.args.get("advance_mode") or "").lower() in {"1", "true", "yes", "on"}
    posting_date_raw = request.args.get("posting_date")
    try:
        posting_date = date.fromisoformat(posting_date_raw) if posting_date_raw else None
    except ValueError:
        abort(400)
    if not source_types:
        abort(400)
    exige_acceso_compania("cash", company, "consultar")
    try:
        candidates = payment_reference_candidates(
            PaymentReferenceCandidateRequest(
                company=company,
                party_type=party_type,
                party_id=party_id,
                source_types=source_types,
                include_orders=include_orders,
                valuation=PaymentReferenceValuationContext(
                    payment_type=request.args.get("payment_type") or None,
                    currency=request.args.get("currency") or None,
                    posting_date=posting_date,
                ),
            )
        )
    except DocumentFlowError as exc:
        abort(exc.status_code)
    return jsonify({"items": candidates})


@api.route("/api/document-flow/payment-reconciliation-candidates")
@login_required
def api_document_flow_payment_reconciliation_candidates():
    """Devuelve pagos abiertos y documentos pendientes para conciliacion masiva."""
    company = request.args.get("company") or request.args.get("company_id") or ""
    party_type = request.args.get("party_type") or ""
    party_id = request.args.get("party_id") or request.args.get("party") or None
    currency = request.args.get("currency") or None
    if not company:
        return jsonify({"error": _("La compañía es obligatoria.")}), 400
    # #1104: los candidatos exponen IDs y saldos de pagos; Caja debe autorizar
    # la consulta además del módulo comercial del tercero.
    exige_acceso_compania("cash", company, "consultar")
    module = {"supplier": "purchases", "customer": "sales"}.get(party_type)
    if module:
        exige_acceso_compania(module, company, "consultar")
    try:
        candidates = payment_reconciliation_candidates(
            company=company,
            party_type=party_type,
            party_id=party_id,
            currency=currency,
            include_monetary_notes=(request.args.get("include_notes") or "").lower() in {"1", "true", "yes", "on"},
        )
    except DocumentFlowError as exc:
        abort(exc.status_code)
    return jsonify(candidates)


@api.route("/api/accounting/arap-reconciliation", methods=["GET", "POST"])
@login_required
def api_accounting_arap_reconciliation():
    """Diagnostica o configura la política de conciliación continua AR/AP↔GL."""
    company = str(request.args.get("company") or request.args.get("company_id") or "").strip()
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        company = str(payload.get("company") or payload.get("company_id") or company).strip()
    if not company:
        return jsonify({"error": _("La compañía es obligatoria.")}), 400
    exige_acceso_compania("accounting", company, "autorizar" if request.method == "POST" else "consultar")

    if request.method == "POST":
        return _save_arap_reconciliation_policy(company)

    return _get_arap_reconciliation_status(company)


def _save_arap_reconciliation_policy(company: str):
    """Valida y persiste la política de conciliación recibida por POST."""
    from cacao_accounting.database import ArApReconciliationPolicy, database

    payload = request.get_json(silent=True) or {}
    mode = str(payload.get("mode") or "strict").strip().lower()
    if mode not in {"strict", "warn", "log"}:
        return jsonify({"error": _("La política debe ser strict, warn o log.")}), 400
    try:
        tolerance = Decimal(str(payload.get("tolerance", "0.01")))
    except Exception:  # noqa: BLE001
        return jsonify({"error": _("La tolerancia debe ser decimal.")}), 400
    if not tolerance.is_finite() or tolerance < 0:
        return jsonify({"error": _("La tolerancia debe ser finita y no negativa.")}), 400
    from cacao_accounting.numbers import coerce_decimal

    try:
        tolerance = coerce_decimal(tolerance, _("tolerancia"), non_negative=True, max_fractional_digits=9)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    row = database.session.execute(
        database.select(ArApReconciliationPolicy).where(ArApReconciliationPolicy.company == company)
    ).scalar_one_or_none()
    if row is None:
        row = ArApReconciliationPolicy(company=company)
        database.session.add(row)
    enabled = payload.get("enabled", True)
    if not isinstance(enabled, bool):
        return jsonify({"error": _("El campo enabled debe ser booleano.")}), 400
    row.mode = mode
    row.tolerance = tolerance
    row.enabled = enabled
    database.session.commit()
    return jsonify({"company": company, "mode": row.mode, "tolerance": str(row.tolerance), "enabled": row.enabled})


def _get_arap_reconciliation_status(company: str):
    """Obtiene los saldos AR/AP y GL para una compañía y fecha de corte."""
    from cacao_accounting.contabilidad.arap_gl_reconciliation import ARAPGLReconciliationError, reconcile_arap_to_gl

    try:
        cutoff = date.fromisoformat(request.args.get("as_of_date") or date.today().isoformat())
    except ValueError:
        return jsonify({"error": _("La fecha de corte no es válida.")}), 400
    try:
        result = reconcile_arap_to_gl(company=company, as_of_date=cutoff)
    except ARAPGLReconciliationError as exc:
        result = exc.result
        status = 409
    else:
        status = 200
    return (
        jsonify(
            {
                "company": result.company,
                "as_of_date": result.as_of_date.isoformat(),
                "mode": result.mode,
                "tolerance": str(result.tolerance),
                "balanced": result.is_balanced,
                "blocked": result.blocked,
                "message": result.message,
                "lines": [
                    {
                        "ledger_id": line.key.ledger_id,
                        "ledger_type": line.key.ledger_type,
                        "party_type": line.key.party_type,
                        "party_id": line.key.party_id,
                        "currency": line.key.currency,
                        "subledger_amount": str(line.subledger_amount),
                        "gl_amount": str(line.gl_amount),
                        "difference": str(line.difference),
                        "tolerance": str(line.tolerance),
                        "balanced": line.is_balanced,
                    }
                    for line in result.lines
                ],
            }
        ),
        status,
    )


@api.route("/api/inventory/stock-bin-snapshot")
@login_required
def api_inventory_stock_bin_snapshot():
    """Devuelve existencia y valuacion actual por item/bodega."""
    company = request.args.get("company") or ""
    item_code = request.args.get("item_code") or ""
    warehouse = request.args.get("warehouse") or ""
    if not company or not item_code or not warehouse:
        abort(400)
    exige_acceso_compania("inventory", company, "consultar")
    bin_row = (
        database.session.execute(
            database.select(StockBin).filter_by(company=company, item_code=item_code, warehouse=warehouse)
        )
        .scalars()
        .first()
    )
    return jsonify(
        {
            "item_code": item_code,
            "warehouse": warehouse,
            "company": company,
            "actual_qty": str(bin_row.actual_qty or 0) if bin_row else "0",
            "reserved_qty": str(bin_row.reserved_qty or 0) if bin_row else "0",
            "valuation_rate": str(bin_row.valuation_rate or 0) if bin_row else "0",
            "stock_value": str(bin_row.stock_value or 0) if bin_row else "0",
        }
    )


@api.route("/api/document-flow/create-target", methods=["POST"])
@login_required
def api_document_flow_create_target():
    """Crea un documento destino desde lineas fuente seleccionadas."""
    try:
        payload = request.get_json(silent=True) or {}
        # #2056: la compañía destino se autoriza antes de resolver fuentes o
        # líneas, para no revelar su existencia a un usuario sin acceso.
        _require_flow_target_access(payload, "crear")
        _require_flow_company_access(payload, "crear")
        _require_flow_source_lines_access(payload, "crear")
        result = create_target_document(payload)
    except DocumentFlowError as exc:
        abort(exc.status_code)
    except (KeyError, ValueError):
        abort(400)
    return jsonify(result), 201


@api.route("/api/document-flow/close-line", methods=["POST"])
@login_required
def api_document_flow_close_line():
    """Cierra manualmente el saldo de una linea fuente."""
    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        _require_flow_company_access(payload, "editar")
        source_type = normalize_doctype(str(payload.get("source_document_type") or payload.get("source_type") or ""))
        source_id = str(payload.get("source_document_id") or payload.get("source_id") or "")
        source_item_id = str(payload.get("source_row_id") or payload.get("source_item_id") or "")
        if source_item_id:
            _require_source_item_access(source_type, source_item_id, source_id, "editar")
        state = close_line_balance(
            source_type=source_type,
            source_id=source_id,
            source_item_id=source_item_id,
            target_type=str(payload.get("target_document_type") or payload.get("target_type") or ""),
            qty=payload.get("qty"),
            uom=str(payload.get("uom") or "") or None,
            reason=str(payload.get("reason") or ""),
        )
    except DocumentFlowError as exc:
        database.session.rollback()
        abort(exc.status_code)
    except (KeyError, ValueError):
        database.session.rollback()
        abort(400)
    # #1466: la respuesta de éxito exige el cierre persistido; el teardown de
    # Flask descarta los cambios si la ruta solo hizo flush.
    database.session.commit()
    return jsonify({"state": state})


@api.route("/api/document-flow/close-document", methods=["POST"])
@login_required
def api_document_flow_close_document():
    """Cierra saldos pendientes de un documento fuente completo."""
    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        _require_flow_company_access(payload, "editar")
        states = close_document_balances(
            source_type=str(payload.get("source_document_type") or payload.get("source_type") or ""),
            source_id=str(payload.get("source_document_id") or payload.get("source_id") or ""),
            target_type=str(payload.get("target_document_type") or payload.get("target_type") or ""),
            reason=str(payload.get("reason") or ""),
        )
    except DocumentFlowError as exc:
        database.session.rollback()
        abort(exc.status_code)
    except (KeyError, ValueError):
        database.session.rollback()
        abort(400)
    database.session.commit()
    return jsonify({"states": states})


@api.route("/api/document-flow/recalculate-status/<document_type>/<document_id>", methods=["POST"])
@login_required
def api_document_flow_recalculate_status(document_type: str, document_id: str):
    """Devuelve el estado documental calculado."""
    _require_document_read_access(document_type, document_id)
    return jsonify({"status": document_status_payload(document_type, document_id)})


@api.route("/api/document-flow/tree")
@login_required
def api_document_flow_tree():
    """Devuelve árbol recursivo upstream/downstream de un documento.

    Parámetros de query:
        document_type   Tipo documental (requerido).
        document_id     ID del documento (requerido).
        direction       ``all`` (defecto), ``upstream`` o ``downstream``.
        max_depth       Profundidad máxima (defecto 10).
        max_nodes       Número máximo de nodos (defecto 100).
    """
    document_type = request.args.get("document_type", "")
    document_id = request.args.get("document_id", "")
    if not document_type or not document_id:
        abort(400)
    _require_document_read_access(document_type, document_id)
    direction = request.args.get("direction", "all")
    if direction not in {"all", "upstream", "downstream"}:
        abort(400)
    try:
        max_depth = int(request.args.get("max_depth") or 10)
        max_nodes = int(request.args.get("max_nodes") or 100)
    except ValueError:
        abort(400)
    return jsonify(
        build_document_flow_tree(document_type, document_id, direction=direction, max_depth=max_depth, max_nodes=max_nodes)
    )


def _source_items_or_abort(source_type: str, source_id: str, *, default_target_type: str | None = None):
    """Get source items or abort with error status."""
    try:
        _require_document_read_access(source_type, source_id)
        target_type = request.args.get("target_type") or default_target_type
        return get_source_items(source_type, source_id, target_type)
    except DocumentFlowError as exc:
        abort(exc.status_code)


def _lookup_related_document_ids(related_doctype: str, related_id: str, doctype_key: str) -> list[str]:
    """Get target document IDs related to a source document."""
    if not related_doctype or not related_id:
        return []
    from cacao_accounting.database import DocumentRelation, database

    rows_as_target = (
        database.session.execute(
            database.select(DocumentRelation.target_id)
            .filter_by(source_type=related_doctype, source_id=related_id, target_type=doctype_key)
            .distinct()
        )
        .scalars()
        .all()
    )
    rows_as_source = (
        database.session.execute(
            database.select(DocumentRelation.source_id)
            .filter_by(target_type=related_doctype, target_id=related_id, source_type=doctype_key)
            .distinct()
        )
        .scalars()
        .all()
    )
    return list(set(rows_as_target) | set(rows_as_source))


def _fetch_documents_by_ids(spec: DocumentType, target_ids: list[str]) -> list[Any]:
    """Fetch documents by their primary key IDs."""
    if not target_ids:
        return []
    from cacao_accounting.database import database

    pk_col = getattr(spec.header_model, "id", None)
    if pk_col is None:
        return []
    return list(database.session.execute(database.select(spec.header_model).where(pk_col.in_(target_ids))).scalars().all())


def _filter_authorized_documents(documents: list[Any], doctype_key: str) -> list[Any]:
    """Filter out documents the user cannot access (company-scoped).

    Usa la misma política de módulos alternativos que `_require_document_read_access`
    (#1411): una orden o recepción de compra es legible desde Compras o
    Inventario, y una nota de entrega desde Ventas o Inventario.
    """
    modules = _document_read_access_modules(doctype_key)
    if not modules:
        return documents
    return [
        document
        for document in documents
        if document_matches_type(doctype_key, document)
        and _puede_leer_documento_compania(doctype_key, getattr(document, "company", None))
    ]


def _require_hierarchy_company_access(node: Any) -> None:
    """Authorize accounting hierarchy data and reject cross-company tree links."""
    company = getattr(node, "entity", None)
    exige_acceso_compania("accounting", company, "consultar")
    related_nodes = [node.parent, *node.children, *node.ancestors, *node.descendants]
    if any(getattr(related, "entity", None) != company for related in related_nodes if related is not None):
        abort(404)


@api.route("/document-flow/list/<doctype>")
@login_required
def document_flow_related_list(doctype: str):
    """Muestra una lista de documentos filtrada por relacion documental."""
    doctype_key = normalize_doctype(doctype)
    spec = DOCUMENT_TYPES.get(doctype_key)
    if not spec:
        abort(404)
    spec = cast(DocumentType, spec)

    related_doctype = normalize_doctype(request.args.get("related_doctype", ""))
    related_id = request.args.get("related_id", "")

    related_doc = _require_document_read_access(related_doctype, related_id) if related_doctype and related_id else None
    related_no = getattr(related_doc, "document_no", related_id) if related_doc else related_id

    related_spec = DOCUMENT_TYPES.get(related_doctype, None)
    related_label = related_spec.label if related_spec and related_spec.label else related_doctype

    target_ids = _lookup_related_document_ids(related_doctype, related_id, doctype_key)

    documents = _fetch_documents_by_ids(spec, target_ids)

    documents = _filter_authorized_documents(documents, doctype_key)

    return render_template(
        "document_flow_related_list.html",
        spec=spec,
        documents=documents,
        related_doctype=related_doctype,
        related_id=related_id,
        related_no=related_no,
        related_label=related_label,
        titulo=_("Documentos relacionados") + f" — {spec.label}",
    )


@api.route("/api/business-unit/<id_or_code>/hierarchy")
@login_required
def api_business_unit_hierarchy(id_or_code: str):
    """Devuelve la jerarquía completa de una Unidad de Negocio."""
    from cacao_accounting.database import BusinessUnit

    node = database.session.get(BusinessUnit, id_or_code)
    if not node:
        node = database.session.execute(database.select(BusinessUnit).filter_by(code=id_or_code)).scalar_one_or_none()
    if not node:
        abort(404)
    _require_hierarchy_company_access(node)

    return jsonify(
        {
            "parent": {"id": node.parent.id, "code": node.parent.code, "name": node.parent.name} if node.parent else None,
            "children": [{"id": c.id, "code": c.code, "name": c.name} for c in node.children],
            "ancestors": [{"id": a.id, "code": a.code, "name": a.name} for a in node.ancestors],
            "descendants": [{"id": d.id, "code": d.code, "name": d.name} for d in node.descendants],
        }
    )


@api.route("/api/unit/<id_or_code>/hierarchy")
@login_required
def api_unit_hierarchy(id_or_code: str):
    """Devuelve la jerarquía completa de una Unidad de Negocio (Unit)."""
    from cacao_accounting.database import Unit

    node = database.session.get(Unit, id_or_code)
    if not node:
        node = database.session.execute(database.select(Unit).filter_by(code=id_or_code)).scalar_one_or_none()
    if not node:
        abort(404)
    _require_hierarchy_company_access(node)

    return jsonify(
        {
            "parent": {"id": node.parent.id, "code": node.parent.code, "name": node.parent.name} if node.parent else None,
            "children": [{"id": c.id, "code": c.code, "name": c.name} for c in node.children],
            "ancestors": [{"id": a.id, "code": a.code, "name": a.name} for a in node.ancestors],
            "descendants": [{"id": d.id, "code": d.code, "name": d.name} for d in node.descendants],
        }
    )


@api.route("/api/project/<id_or_code>/hierarchy")
@login_required
def api_project_hierarchy(id_or_code: str):
    """Devuelve la jerarquía completa de un Proyecto."""
    from cacao_accounting.database import Project

    node = database.session.get(Project, id_or_code)
    if not node:
        node = database.session.execute(database.select(Project).filter_by(code=id_or_code)).scalar_one_or_none()
    if not node:
        abort(404)
    _require_hierarchy_company_access(node)

    return jsonify(
        {
            "parent": {"id": node.parent.id, "code": node.parent.code, "name": node.parent.name} if node.parent else None,
            "children": [{"id": c.id, "code": c.code, "name": c.name} for c in node.children],
            "ancestors": [{"id": a.id, "code": a.code, "name": a.name} for a in node.ancestors],
            "descendants": [{"id": d.id, "code": d.code, "name": d.name} for d in node.descendants],
        }
    )
