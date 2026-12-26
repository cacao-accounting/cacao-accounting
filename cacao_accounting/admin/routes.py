# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo administrativo."""

from decimal import Decimal, InvalidOperation
from io import BytesIO
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, session, url_for

from flask_login import current_user, login_required

from sqlalchemy.exc import IntegrityError

from cacao_accounting.auth import helpers, proteger_passwd

from cacao_accounting.auth.forms import (
    RoleForm,
    UserCreateForm,
    UserCompanyAccessForm,
    UserEditForm,
    UserPasswordForm,
    UserRoleForm,
)

from cacao_accounting.decorators import modulo_activo

from cacao_accounting.database import (
    Accounts,
    ApprovalMatrix,
    ApprovalRequest,
    Book,
    CompanyDefaultAccount,
    Currency,
    DimensionType,
    DimensionValue,
    Entity,
    Item,
    ItemPrice,
    Modules,
    PartyGroup,
    Party,
    PaymentTerms,
    PriceList,
    PurchaseMatchingConfig,
    Roles,
    RolesAccess,
    SalesMatchingConfig,
    TAX_TYPES,
    Tax,
    TaxTemplate,
    TaxTemplateItem,
    UOM,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.dimension_identity import normalize_dimension_value
from cacao_accounting.dimension_service import dimension_value_exists
from cacao_accounting.email_identity import normalize_user_email
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS


from cacao_accounting.contabilidad.default_accounts import (
    DEFAULT_ACCOUNT_DEFINITIONS,
    DEFAULT_ACCOUNT_FIELDS,
    DefaultAccountError,
    default_account_rows,
    get_company_default_accounts,
    upsert_company_default_accounts,
)


from cacao_accounting.modulos import listado_modulos, obtener_modulos_disponibles, sincronizar_modulos

from cacao_accounting.printing.settings import (
    DEFAULT_VALIDATION_BASE_URL,
    external_validation_base_url,
    external_validation_enabled,
    save_external_validation_settings,
)

from cacao_accounting.inventario.valuation_settings import (
    company_has_inventory_activity,
    get_company_valuation_method,
    list_companies_with_valuation,
    update_company_valuation_method,
    valuation_method_choices,
    valuation_method_label,
)

from cacao_accounting.compras.purchase_sourcing_service import (
    get_purchase_sourcing_config,
    set_purchase_sourcing_config,
)

from cacao_accounting.admin.navigation import CONFIGURATION_SECTIONS
from cacao_accounting.admin.services import (
    LAST_ADMIN_REQUIRED_MESSAGE,
    _acquire_last_admin_lock,
    _apply_user_edit,
    _can_create_user,
    _commit_last_admin_transition,
    _crear_usuario_desde_form,
    _date_form,
    _decimal_form,
    replace_user_company_access,
    _email_settings_values,
    _handle_approval_matrix_post,
    _obtener_modulos_disponibles,
    _obtener_permisos_por_rol,
    _obtener_rol,
    _obtener_roles_disponibles,
    _obtener_roles_por_usuario,
    _obtener_usuario,
    _populate_portal_choices,
    _process_pending_approval_post,
    _require_system_admin,
    _save_email_settings,
    _set_user_active,
    _send_email_test,
    _user_email_is_taken,
    visible_pending_approval_items,
    _validar_creacion_usuario,
    _validate_portal_fields,
    _would_leave_no_admin,
)

from cacao_accounting.admin.session_security_service import (
    desbloquear_cuenta_usuario,
    is_session_security_enabled,
    listar_cuentas_bloqueadas,
    lockout_minutes_remaining,
    listar_todos_dispositivos,
    revocar_dispositivo,
    set_session_security_enabled,
    smtp_is_configured,
)
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.pricing_access import (
    can_access_price_list_company,
    user_can_edit_price_list,
    user_can_manage_price_lists,
)
from cacao_accounting.price_management import (
    PriceImportError,
    apply_price_import,
    build_price_export,
    clear_preview_upload,
    export_price_rows,
    load_preview_upload,
    lock_price_list,
    preview_price_import,
    save_preview_upload,
)

from cacao_accounting.tax_rule_service import (
    TaxRuleServiceError,
    create_tax_rule,
    deactivate_tax_rule,
    get_tax_rule,
    list_tax_rules,
    update_tax_rule,
)

from cacao_accounting.contabilidad.ledger_mapping_service import (
    LedgerMappingError,
    create_ledger_mapping_rule,
    deactivate_ledger_mapping_rule,
    list_ledger_mapping_rules,
)


from cacao_accounting.i18n import _, _l
from cacao_accounting.tax_pricing_service import TaxPricingError, validate_tax_template_applicability

ADMIN_LISTA_IMPUESTOS = "admin.lista_impuestos"
ADMIN_LISTA_PLANTILLAS_IMPUESTO = "admin.lista_plantillas_impuesto"
ADMIN_ITEMS_PLANTILLA_IMPUESTO = "admin.items_plantilla_impuesto"
ADMIN_LISTA_PRECIOS = "admin.lista_precios"
ADMIN_CONDICIONES_PAGO = "admin.condiciones_pago"
MENSAJE_TARIFA_DUPLICADA = "Ya existe una tarifa con los mismos criterios para este artículo."
ADMIN_PRECIOS_ITEM = "admin.precios_item"
ADMIN_CONFIG_CONCILIACION_COMPRAS = "admin.config_conciliacion_compras"
ADMIN_CONFIG_CONCILIACION_VENTAS = "admin.config_conciliacion_ventas"


def _require_price_list_editor() -> None:
    """Allow catalog maintenance to admins and active sales/purchasing managers."""
    if not current_user.is_authenticated or not user_can_manage_price_lists():
        abort(403)


def _price_list_reference_error(company: str | None, currency: str | None) -> str | None:
    """Valida que compañía y moneda existan antes de crear una lista."""
    if company:
        company_id = database.session.execute(database.select(Entity.id).filter_by(code=company)).scalar_one_or_none()
        if company_id is None:
            return _("La compañía seleccionada no existe.")
    if currency:
        currency_id = database.session.execute(
            database.select(Currency.id).filter_by(code=currency, active=True)
        ).scalar_one_or_none()
        if currency_id is None:
            return _("La moneda seleccionada no existe o no está activa.")
    return None


def _can_access_price_list_company(price_list: PriceList) -> bool:
    """Comprueba que la lista pertenezca al alcance de compañía del usuario.

    La autorización de escritura la exige `_require_price_list_editor`; esta
    guarda solo resuelve el alcance por compañía de una lista concreta.
    """
    return can_access_price_list_company(price_list)


def _require_price_list_company_access(price_list: PriceList) -> None:
    """Exige permiso de edición y compañía sobre la lista concreta."""
    if not user_can_edit_price_list(price_list):
        abort(403)


admin = Blueprint("admin", __name__, template_folder="templates")

LISTA_MODULOS = "admin.lista_modulos"

CUENTAS_PREDETERMINADAS = "admin.cuentas_predeterminadas"

USUARIO_NO_ENCONTRADO = _l("Usuario no encontrado.")

LISTA_USUARIOS = "admin.lista_usuarios"

LISTA_ROLES = "admin.lista_roles"

ADMIN_LISTA_GRUPOS_TERCEROS = "admin.lista_grupos_terceros"
_PARTY_GROUP_TYPES = frozenset({"customer", "supplier"})

DESKTOP_SINGLE_ADMIN_MESSAGE = _l("En modo escritorio solo se permite un usuario administrador.")

LISTA_VALUACION_INVENTARIO = "admin.configuracion_valuacion_inventario"

BUDGET_CONTROL_VALID_ACTIONS = ("do_nothing", "notify", "block")

ADMIN_APPROVAL_MATRIX_ENDPOINT = "admin.config_approval_matrix"

ADMIN_CONTROL_PRESUPUESTARIO_ENDPOINT = "admin.config_control_presupuestario"

DEBE_SELECCIONAR_COMPANIA_MSG = "Debe seleccionar una compania."

SESSION_SECURITY_SETTINGS_ENDPOINT = "admin.session_security_settings"


@admin.route("/admin")
@admin.route("/ajustes")
@admin.route("/administracion")
@admin.route("/configuracion")
@admin.route("/settings")
@login_required
@modulo_activo("admin")
def admin_():
    """Definición del modulo administrativo."""
    return render_template("admin.html", configuration_sections=CONFIGURATION_SECTIONS)


@admin.route("/settings/modules", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_modulos():
    """Administra los módulos instalados en el sistema."""
    _require_system_admin()
    sincronizar_modulos()

    if request.method == "POST":
        module_id = request.form.get("module_id")
        action = request.form.get("action")
        module = database.session.get(Modules, module_id) if module_id else None

        if module is None:
            flash(_("Módulo no encontrado."), "danger")
            return redirect(url_for(LISTA_MODULOS))

        if module.module == "admin":
            flash(_("El módulo administrativo no puede deshabilitarse."), "danger")
            return redirect(url_for(LISTA_MODULOS))

        if action == "toggle":
            module.enabled = not module.enabled
            database.session.commit()
            estado = _("habilitado") if module.enabled else _("deshabilitado")
            flash(_("Módulo %(module)s %(status)s correctamente.") % {"module": module.module, "status": estado}, "success")
            return redirect(url_for(LISTA_MODULOS))

    datos = listado_modulos()
    modulos_disponibles = obtener_modulos_disponibles()
    modulos_por_tipo = []
    standard_names = {item["module"] for item in modulos_disponibles if item["type"] == "estandar"}

    for registro in datos["modulos"]:
        modulos_por_tipo.append(
            {
                "id": registro.id,
                "module": registro.module,
                "enabled": registro.enabled,
                "default": registro.default,
                "type": "Estándar" if registro.module in standard_names else "Plugin",
                "package": next(
                    (item["package"] for item in modulos_disponibles if item["module"] == registro.module),
                    None,
                ),
            }
        )
    return render_template(
        "admin/modulos.html",
        modulos=modulos_por_tipo,
    )


@admin.route("/settings/language", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def configuracion_idioma():
    """Configuración del idioma predeterminado del sistema."""
    _require_system_admin()
    from cacao_accounting.setup.catalogs import LANGUAGE_CHOICES
    from cacao_accounting.setup.service import SETUP_LANGUAGE, get_setup_value, set_setup_value

    if request.method == "POST":
        selected_lang = request.form.get("language")
        valid_codes = [code for code, _ in LANGUAGE_CHOICES]
        if selected_lang in valid_codes:
            set_setup_value(SETUP_LANGUAGE, selected_lang)
            database.session.commit()
            flash(_("Idioma del sistema actualizado correctamente."), "success")
            return redirect(url_for("admin.configuracion_idioma"))
        flash(_("Idioma seleccionado no es válido."), "danger")

    current_lang = get_setup_value(SETUP_LANGUAGE, "es")
    return render_template(
        "admin/system_language.html",
        current_language=current_lang,
        language_choices=LANGUAGE_CHOICES,
    )


@admin.route("/settings/external-document-validation", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def external_document_validation_settings():
    """Administra la validacion externa de documentos impresos."""
    _require_system_admin()
    if request.method == "POST":
        enabled = request.form.get("enabled") == "on"
        base_url = request.form.get("base_url") or DEFAULT_VALIDATION_BASE_URL
        try:
            save_external_validation_settings(enabled=enabled, base_url=base_url)
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template(
                "admin/external_document_validation.html",
                enabled=enabled,
                base_url=(base_url or "").strip(),
                fallback_url=DEFAULT_VALIDATION_BASE_URL,
            )
        flash(_("Configuración de validación externa guardada correctamente."), "success")
        return redirect(url_for("admin.external_document_validation_settings"))

    return render_template(
        "admin/external_document_validation.html",
        enabled=external_validation_enabled(),
        base_url=external_validation_base_url(),
        fallback_url=DEFAULT_VALIDATION_BASE_URL,
    )


@admin.route("/settings/email", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def email_settings():
    """Administra la configuración del servidor de correo electrónico SMTP (Cloud-Only)."""
    _require_system_admin()
    if is_desktop_mode():
        abort(403)

    if request.method == "POST":
        if request.form.get("action") == "test_email":
            _send_email_test()
            return redirect(url_for("admin.email_settings"))
        try:
            _save_email_settings()
        except ValueError as exc:
            flash(_(str(exc)), "danger")
        else:
            flash(_("Configuración de correo electrónico guardada correctamente."), "success")
        return redirect(url_for("admin.email_settings"))

    settings = _email_settings_values()

    return render_template(
        "admin/email_settings.html",
        smtp_server=settings["smtp_server"],
        smtp_port=settings["smtp_port"],
        smtp_user=settings["smtp_user"],
        smtp_use_tls=settings["smtp_use_tls"].lower() in ("true", "1", "yes", "y", "on"),
        smtp_from_email=settings["smtp_from_email"],
        disable_transaction_emails=settings["disable_transaction_emails"].lower() in ("true", "1", "yes", "y", "on"),
        titulo=_("Configuración de Correo Electrónico"),
    )


@admin.route("/settings/email-log")
@login_required
@modulo_activo("admin")
def email_log():
    """Muestra la bitácora y cola de correos electrónicos del sistema (Cloud-Only)."""
    _require_system_admin()
    if is_desktop_mode():
        abort(403)

    from cacao_accounting.database import EmailQueue

    page = request.args.get("page", 1, type=int)
    search = (request.args.get("search") or "").strip()
    status_filter = (request.args.get("status") or "").strip()

    query = database.select(EmailQueue)

    if search:
        query = query.where(
            EmailQueue.recipient.ilike(f"%{search}%")
            | EmailQueue.subject.ilike(f"%{search}%")
            | EmailQueue.document_id.ilike(f"%{search}%")
        )

    if status_filter:
        query = query.where(EmailQueue.status == status_filter)

    query = query.order_by(EmailQueue.created.desc())

    consulta = database.paginate(query, page=page, per_page=20)

    return render_template(
        "admin/email_log.html",
        consulta=consulta,
        titulo=_("Bitácora de Correos Electrónicos"),
    )


@admin.route("/settings/email-log/<queue_id>/retry", methods=["POST"])
@login_required
@modulo_activo("admin")
def email_log_retry(queue_id: str):
    """Reintenta el envío de un correo electrónico desde la bitácora."""
    _require_system_admin()
    if is_desktop_mode():
        abort(403)

    from cacao_accounting.messaging.email import retry_email_queue_item, EmailError

    try:
        retry_email_queue_item(queue_id)
        flash(_("Correo reenviado exitosamente."), "success")
    except EmailError as exc:
        flash(_(str(exc)), "danger")
    except Exception as exc:
        flash(_("Error al reintentar envío: %(error)s") % {"error": exc}, "danger")

    return redirect(url_for("admin.email_log"))


@admin.route("/settings/inventory-valuation", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def configuracion_valuacion_inventario():
    """Administra el metodo global de valuacion de inventario por compania."""
    _require_system_admin()
    companies = database.session.execute(database.select(Entity).order_by(Entity.code)).scalars().all()
    selected_company = request.form.get("company") or request.args.get("company") or (companies[0].code if companies else "")
    company_codes = {str(company.code) for company in companies}
    if selected_company and selected_company not in company_codes:
        flash(_("La compañía seleccionada no existe."), "danger")
        return redirect(url_for(LISTA_VALUACION_INVENTARIO))

    if request.method == "POST":
        if not selected_company:
            flash(_(DEBE_SELECCIONAR_COMPANIA_MSG), "danger")
            return redirect(url_for(LISTA_VALUACION_INVENTARIO))
        try:
            update_company_valuation_method(selected_company, request.form.get("valuation_method") or "")
        except ValueError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
        else:
            database.session.commit()
            flash(_("Método de valuacion guardado correctamente."), "success")
        return redirect(url_for(LISTA_VALUACION_INVENTARIO, company=selected_company))

    current_method = get_company_valuation_method(selected_company) if selected_company else "moving_average"
    locked = company_has_inventory_activity(selected_company) if selected_company else False

    return render_template(
        "admin/inventory_valuation.html",
        companies=companies,
        company_rows=list_companies_with_valuation(),
        selected_company=selected_company,
        valuation_choices=valuation_method_choices(),
        current_method=current_method,
        current_method_label=valuation_method_label(current_method),
        locked=locked,
        titulo=_("Valuacion de inventarios"),
    )


def _tax_account_labels(taxes: list[Tax]) -> dict[str, str]:
    """Build readable chart-of-account labels for the tax list."""
    account_ids = {tax.account_id for tax in taxes if tax.account_id}
    if not account_ids:
        return {}
    account_rows = database.session.execute(
        database.select(Accounts.id, Accounts.code, Accounts.name).where(Accounts.id.in_(account_ids))
    ).all()
    return {
        account_id: f"{code} - {name}" if code and name else name or code or account_id
        for account_id, code, name in account_rows
    }


@admin.route("/settings/taxes", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_impuestos():
    """Administra impuestos y cargos de compra/venta."""
    _require_system_admin()
    if request.method == "POST":
        try:
            rate = _decimal_form("rate", max_fractional_digits=MAX_CURRENCY_DECIMALS)
        except ValueError as exc:
            flash(_(str(exc)), "danger")
            return redirect(url_for(ADMIN_LISTA_IMPUESTOS))
        if not rate.is_finite():
            flash(_("La tasa debe ser finita."), "danger")
            return redirect(url_for(ADMIN_LISTA_IMPUESTOS))
        tax_type = request.form.get("tax_type") or "percentage"
        if tax_type not in TAX_TYPES:
            flash(_("El tipo de impuesto seleccionado no es válido."), "danger")
            return redirect(url_for(ADMIN_LISTA_IMPUESTOS))
        account_id = (request.form.get("account_id") or "").strip() or None
        if account_id:
            account = database.session.get(Accounts, account_id)
            if not account or not account.active:
                flash(_("La cuenta contable seleccionada no es válida."), "danger")
                return redirect(url_for(ADMIN_LISTA_IMPUESTOS))
        tax = Tax(
            name=request.form.get("name") or "",
            rate=rate,
            tax_type=tax_type,
            applies_to=request.form.get("applies_to") or "both",
            account_id=account_id,
            is_charge=bool(request.form.get("is_charge")),
            is_capitalizable=bool(request.form.get("is_capitalizable")),
            is_active=request.form.get("is_active") is not None,
        )
        database.session.add(tax)
        try:
            database.session.commit()
        except IntegrityError:
            database.session.rollback()
            flash(_("No se pudo guardar el impuesto. Verifique las referencias seleccionadas."), "danger")
            return redirect(url_for(ADMIN_LISTA_IMPUESTOS))
        flash(_("Impuesto o cargo creado correctamente."), "success")
        return redirect(url_for(ADMIN_LISTA_IMPUESTOS))
    taxes = database.session.execute(database.select(Tax).order_by(Tax.name)).scalars().all()
    return render_template(
        "admin/taxes.html",
        taxes=taxes,
        account_labels=_tax_account_labels(taxes),
        titulo=_("Impuestos y Cargos"),
    )


@admin.route("/settings/tax-templates", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_plantillas_impuesto():
    """Administra plantillas de impuestos."""
    _require_system_admin()
    if request.method == "POST":
        company = (request.form.get("company") or "").strip() or None
        currency = (request.form.get("currency") or "").strip() or None
        if company:
            entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
            if not entity or not bool(getattr(entity, "enabled", False)):
                flash(_("La compañía seleccionada no es válida."), "danger")
                return redirect(url_for(ADMIN_LISTA_PLANTILLAS_IMPUESTO))
        if currency:
            currency_ok = database.session.execute(
                database.select(Currency.id).filter_by(code=currency, active=True)
            ).scalar_one_or_none()
            if currency_ok is None:
                flash(_("La moneda seleccionada no es válida."), "danger")
                return redirect(url_for(ADMIN_LISTA_PLANTILLAS_IMPUESTO))
        template = TaxTemplate(
            name=request.form.get("name") or "",
            company=company,
            template_type=request.form.get("template_type") or "selling",
            currency=currency,
            is_active=request.form.get("is_active") is not None,
        )
        database.session.add(template)
        try:
            database.session.commit()
        except IntegrityError:
            database.session.rollback()
            flash(_("No se pudo guardar la plantilla de impuestos. Verifique las referencias seleccionadas."), "danger")
            return redirect(url_for(ADMIN_LISTA_PLANTILLAS_IMPUESTO))
        flash(_("Plantilla de impuestos creada correctamente."), "success")
        return redirect(url_for(ADMIN_LISTA_PLANTILLAS_IMPUESTO))
    templates = database.session.execute(database.select(TaxTemplate).order_by(TaxTemplate.name)).scalars().all()
    return render_template("admin/tax_templates.html", templates=templates, titulo=_("Plantillas de Impuestos"))


def _create_tax_template_item_from_post(template: TaxTemplate):
    """Valida y persiste una línea de plantilla de impuestos desde el formulario."""
    try:
        sequence = int(request.form.get("sequence") or 10)
    except (TypeError, ValueError):
        flash(_("La secuencia debe ser un número entero."), "danger")
        return redirect(url_for(ADMIN_ITEMS_PLANTILLA_IMPUESTO, template_id=template.id))
    tax_id = (request.form.get("tax_id") or "").strip()
    tax = database.session.get(Tax, tax_id) if tax_id else None
    if not tax or not tax.is_active:
        flash(_("Selecciona un impuesto activo."), "danger")
        return redirect(url_for(ADMIN_ITEMS_PLANTILLA_IMPUESTO, template_id=template.id))
    try:
        validate_tax_template_applicability(template.template_type, tax.applies_to)
    except TaxPricingError as exc:
        flash(str(exc), "danger")
        return redirect(url_for(ADMIN_ITEMS_PLANTILLA_IMPUESTO, template_id=template.id))
    item = TaxTemplateItem(
        tax_template_id=template.id,
        tax_id=tax.id,
        sequence=sequence,
        calculation_base=request.form.get("calculation_base") or "net_document",
        behavior=request.form.get("behavior") or "additive",
        is_inclusive=bool(request.form.get("is_inclusive")),
    )
    if item.calculation_base not in {"net_document", "previous_total"}:
        flash(_("La base de cálculo del impuesto no es válida."), "danger")
        return redirect(url_for(ADMIN_ITEMS_PLANTILLA_IMPUESTO, template_id=template.id))
    if item.behavior not in {"additive", "deductive"}:
        flash(_("El comportamiento del impuesto no es válido."), "danger")
        return redirect(url_for(ADMIN_ITEMS_PLANTILLA_IMPUESTO, template_id=template.id))
    database.session.add(item)
    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        flash(_("No se pudo agregar la línea de impuesto. Verifique las referencias seleccionadas."), "danger")
        return redirect(url_for(ADMIN_ITEMS_PLANTILLA_IMPUESTO, template_id=template.id))
    flash(_("Linea de impuesto agregada correctamente."), "success")
    return redirect(url_for(ADMIN_ITEMS_PLANTILLA_IMPUESTO, template_id=template.id))


def _tax_template_item_context(template: TaxTemplate) -> dict[str, Any]:
    """Construye las listas y etiquetas fiscales para la vista de líneas."""
    items = (
        database.session.execute(
            database.select(TaxTemplateItem).filter_by(tax_template_id=template.id).order_by(TaxTemplateItem.sequence)
        )
        .scalars()
        .all()
    )
    applicable_values = {
        "buying": {"purchase", "both"},
        "selling": {"sales", "both"},
    }.get(template.template_type, set())
    taxes = (
        database.session.execute(
            database.select(Tax).filter(Tax.is_active.is_(True), Tax.applies_to.in_(applicable_values)).order_by(Tax.name)
        )
        .scalars()
        .all()
    )
    tax_labels = {tax.id: tax.name for tax in taxes}
    referenced_tax_ids = {item.tax_id for item in items if item.tax_id}
    if referenced_tax_ids:
        referenced = database.session.execute(database.select(Tax).where(Tax.id.in_(referenced_tax_ids))).scalars().all()
        tax_labels.update({tax.id: tax.name for tax in referenced if tax.id not in tax_labels})
    return {"template": template, "items": items, "taxes": taxes, "tax_labels": tax_labels}


@admin.route("/settings/tax-templates/<template_id>/items", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def items_plantilla_impuesto(template_id: str):
    """Administra lineas de una plantilla de impuestos."""
    _require_system_admin()
    template = database.session.get(TaxTemplate, template_id)
    if not template:
        abort(404)
    if request.method == "POST":
        return _create_tax_template_item_from_post(template)
    return render_template("admin/tax_template_items.html", **_tax_template_item_context(template))


def _tax_rule_form_state(rule: Any, form: Any) -> SimpleNamespace:
    """Reconstruye una regla fiscal con los valores enviados para el re-render."""
    defaults = {
        "name": "",
        "company": "",
        "concept": "",
        "applies_to": "both",
        "level": "transaction",
        "merge_strategy": "override",
        "tax_type": "tax",
        "calculation_method": "percentage",
        "rate": "0",
        "amount": "0",
        "base_mode": "goods",
        "include_concepts": "",
        "exclude_concepts": "",
        "allowed_item_categories": "",
        "sequence": "10",
        "accounting_treatment": "separate_tax_account",
        "recognition_event": "invoice",
        "account_id": "",
        "currency": "",
        "country": "",
        "valid_from": None,
        "valid_to": None,
        "allocation_method": "",
    }
    # #2017: `form.get(field, default)` conserva una cadena vacía enviada por
    # el usuario; solo aplica el default cuando el campo no viene en el POST.
    values = {field: form.get(field, default) for field, default in defaults.items()}
    values.update(
        {
            field: form.get(field) is not None
            for field in (
                "affects_inventory",
                "affects_cost",
                "affects_document_total",
                "affects_settlement",
                "participates_in_next_base",
                "is_active",
            )
        }
    )
    return SimpleNamespace(
        id=getattr(rule, "id", None),
        **values,
    )


@admin.route("/tax-rules", methods=["GET", "POST"])
@admin.route("/settings/tax-rules", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_reglas_fiscales():
    """Administra reglas fiscales configurables."""
    _require_system_admin()
    editing_rule_id = request.args.get("edit")
    editing_rule = get_tax_rule(editing_rule_id) if editing_rule_id else None
    if request.method == "POST":
        try:
            create_tax_rule(request.form)
            database.session.commit()
        except TaxRuleServiceError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
            editing_rule = _tax_rule_form_state(editing_rule, request.form)
        else:
            flash(_("Regla fiscal creada correctamente."), "success")
            return redirect(url_for("admin.lista_reglas_fiscales"))
    search_name = request.args.get("name", "").strip()
    search_concept = request.args.get("concept", "").strip()
    rules = list_tax_rules()
    if search_name:
        rules = [rule for rule in rules if search_name.casefold() in (rule.name or "").casefold()]
    if search_concept:
        rules = [rule for rule in rules if search_concept.casefold() in (rule.concept or "").casefold()]
    company_codes = {rule.company for rule in rules if rule.company}
    company_currencies = {}
    if company_codes:
        entities = database.session.execute(database.select(Entity).where(Entity.code.in_(company_codes))).scalars().all()
        company_currencies = {entity.code: entity.currency or "" for entity in entities}
    rule_currencies = {rule.id: rule.currency or company_currencies.get(rule.company, "") for rule in rules}
    accounts = database.session.execute(database.select(Accounts).order_by(Accounts.entity, Accounts.code)).scalars().all()
    account_labels = {str(account.id): f"{account.code} - {account.name}" for account in accounts}
    return render_template(
        "admin/tax_rules.html",
        rules=rules,
        editing_rule=editing_rule,
        show_form=bool(editing_rule or request.args.get("new") == "1" or request.method == "POST"),
        search_name=search_name,
        search_concept=search_concept,
        rule_currencies=rule_currencies,
        accounts=accounts,
        account_labels=account_labels,
    )


def _party_group_type_change_blocked(group: PartyGroup, submitted_type: str) -> bool:
    """Indica si el cambio de tipo dejaría terceros incompatibles con el grupo."""
    if submitted_type == group.group_type:
        return False
    if submitted_type == "customer":
        incompatible = database.or_(Party.is_customer.is_(False), Party.is_supplier.is_(True))
    else:
        incompatible = database.or_(Party.is_supplier.is_(False), Party.is_customer.is_(True))
    dependiente = database.session.execute(
        database.select(Party.id).where(Party.party_group_id == group.id, incompatible)
    ).first()
    return dependiente is not None


@admin.route("/settings/party-groups", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_grupos_terceros():
    """Administra tipos globales de clientes y proveedores."""
    _require_system_admin()
    group_type = request.args.get("group_type") or request.form.get("group_type") or ""
    if group_type not in _PARTY_GROUP_TYPES:
        group_type = ""
    if request.method == "POST":
        submitted_type = request.form.get("group_type") or "customer"
        if submitted_type not in _PARTY_GROUP_TYPES:
            flash(_("El tipo de grupo de terceros debe ser cliente o proveedor."), "danger")
        else:
            group = PartyGroup(
                group_type=submitted_type,
                name=request.form.get("name") or "",
                description=request.form.get("description") or None,
                is_active=request.form.get("is_active") is not None,
            )
            database.session.add(group)
            try:
                database.session.commit()
            except IntegrityError:
                database.session.rollback()
                flash(_("Ya existe un tipo de tercero con ese nombre."), "danger")
            else:
                flash(_("Tipo de tercero creado correctamente."), "success")
                return redirect(url_for(ADMIN_LISTA_GRUPOS_TERCEROS, group_type=group.group_type))
    query = database.select(PartyGroup)
    if group_type:
        query = query.filter(PartyGroup.group_type == group_type)
    groups = database.session.execute(query.order_by(PartyGroup.group_type, PartyGroup.name)).scalars().all()
    return render_template("admin/party_groups.html", groups=groups, group_type=group_type)


def _party_group_update_error(group: PartyGroup, submitted_type: str) -> str | None:
    """Valida el tipo solicitado para un grupo de terceros."""
    if submitted_type not in _PARTY_GROUP_TYPES:
        return _("El tipo de grupo de terceros debe ser cliente o proveedor.")
    if _party_group_type_change_blocked(group, submitted_type):
        # #1724: el FK conservar? el grupo y dejar? terceros con un rol
        # incompatible; se exige reasignarlos antes de cambiar el tipo.
        return _(
            "No se puede cambiar el tipo del grupo mientras existan terceros asignados "
            "incompatibles con el nuevo tipo. Reasigne esas relaciones primero."
        )
    return None


def _apply_party_group_form(group: PartyGroup, submitted_type: str) -> None:
    """Aplica los campos editables del formulario al grupo de terceros."""
    group.group_type = submitted_type
    group.name = request.form.get("name") or ""
    group.description = request.form.get("description") or None
    group.is_active = request.form.get("is_active") is not None


def _update_party_group_from_post(group: PartyGroup) -> str | None:
    """Procesa el POST de edición y devuelve el tipo al que redirigir, si aplica."""
    from cacao_accounting.party_management import locked_party_group

    try:
        locked_group = locked_party_group(group.id)
        if not locked_group:
            abort(404)
    except ValueError as exc:
        database.session.rollback()
        flash(str(exc), "danger")
        return None

    submitted_type = request.form.get("group_type") or locked_group.group_type
    if not submitted_type:
        return None
    error = _party_group_update_error(locked_group, submitted_type)
    if error:
        flash(error, "danger")
        return None
    _apply_party_group_form(locked_group, submitted_type)
    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        flash(_("Ya existe un tipo de tercero con ese nombre."), "danger")
        return None
    flash(_("Tipo de tercero actualizado correctamente."), "success")
    return locked_group.group_type


@admin.route("/settings/party-groups/<group_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def editar_grupo_tercero(group_id: str):
    """Edita un tipo global de tercero."""
    _require_system_admin()
    group = database.session.get(PartyGroup, group_id)
    if not group:
        abort(404)
    if request.method == "POST":
        redirect_type = _update_party_group_from_post(group)
        if redirect_type is not None:
            return redirect(url_for(ADMIN_LISTA_GRUPOS_TERCEROS, group_type=redirect_type))
        group = database.session.get(PartyGroup, group_id) or group

    groups = (
        database.session.execute(database.select(PartyGroup).order_by(PartyGroup.group_type, PartyGroup.name)).scalars().all()
    )
    return render_template("admin/party_groups.html", groups=groups, editing_group=group, group_type=group.group_type)


@admin.route("/settings/party-groups/<group_id>/toggle", methods=["POST"])
@login_required
@modulo_activo("admin")
def alternar_grupo_tercero(group_id: str):
    """Activa o desactiva un tipo global de tercero."""
    _require_system_admin()
    group = database.session.get(PartyGroup, group_id)
    if not group:
        abort(404)
    group.is_active = not group.is_active
    database.session.commit()
    flash(_("Estado del tipo de tercero actualizado correctamente."), "success")
    return redirect(url_for(ADMIN_LISTA_GRUPOS_TERCEROS, group_type=group.group_type))


ADMIN_LISTA_DIMENSIONES = "admin.lista_dimensiones"


def _create_dimension_type_from_request() -> Any:
    """Crea un tipo de dimensión y devuelve la redirección de resultado."""
    name = (request.form.get("name") or "").strip()
    if not name:
        flash(_("El nombre del tipo de dimensión es obligatorio."), "danger")
        return redirect(url_for(ADMIN_LISTA_DIMENSIONES))
    dimension_type = DimensionType(name=name, is_active=request.form.get("is_active") is not None)
    database.session.add(dimension_type)
    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        flash(_("Ya existe un tipo de dimensión con ese nombre."), "danger")
    else:
        flash(_("Tipo de dimensión creado correctamente."), "success")
    return redirect(url_for(ADMIN_LISTA_DIMENSIONES))


def _add_dimension_value_from_request() -> Any:
    """Agrega un valor dimensional único y devuelve la redirección de resultado."""
    dimension_type_id = (request.form.get("dimension_type_id") or "").strip()
    value = (request.form.get("value") or "").strip()
    company = (request.form.get("company") or "").strip() or None
    if not dimension_type_id or not value:
        flash(_("Seleccione un tipo de dimensión y proporcione un valor."), "danger")
        return redirect(url_for(ADMIN_LISTA_DIMENSIONES))
    try:
        normalized_value = normalize_dimension_value(value)
    except ValueError:
        flash(_("Seleccione un tipo de dimensión y proporcione un valor."), "danger")
        return redirect(url_for(ADMIN_LISTA_DIMENSIONES))
    dimension_type = database.session.get(DimensionType, dimension_type_id)
    if not dimension_type or not dimension_type.is_active:
        flash(_("El tipo de dimensión seleccionado no es válido."), "danger")
        return redirect(url_for(ADMIN_LISTA_DIMENSIONES))
    if company:
        entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
        if not entity or not bool(getattr(entity, "enabled", False)):
            flash(_("La compañía seleccionada no es válida."), "danger")
            return redirect(url_for(ADMIN_LISTA_DIMENSIONES))
    if dimension_value_exists(dimension_type_id, normalized_value, company):
        flash(_("Ya existe un valor de dimensión con ese nombre en este ámbito."), "danger")
        return redirect(url_for(ADMIN_LISTA_DIMENSIONES))
    database.session.add(
        DimensionValue(
            dimension_type_id=dimension_type_id,
            value=value,
            normalized_value=normalized_value,
            company=company,
            is_active=True,
        )
    )
    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        if dimension_value_exists(dimension_type_id, normalized_value, company):
            flash(_("Ya existe un valor de dimensión con ese nombre en este ámbito."), "danger")
        else:
            flash(_("No se pudo agregar el valor de dimensión. Verifique las referencias seleccionadas."), "danger")
        return redirect(url_for(ADMIN_LISTA_DIMENSIONES))
    flash(_("Valor de dimensión agregado correctamente."), "success")
    return redirect(url_for(ADMIN_LISTA_DIMENSIONES))


@admin.route("/settings/dimensions", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_dimensiones():
    """Administra tipos y valores de dimensiones analíticas extensibles."""
    _require_system_admin()
    if request.method == "POST":
        action = request.form.get("action") or ""
        if action == "create_type":
            return _create_dimension_type_from_request()
        if action == "add_value":
            return _add_dimension_value_from_request()

    dimension_types = database.session.execute(database.select(DimensionType).order_by(DimensionType.name)).scalars().all()
    dimension_values = (
        database.session.execute(
            database.select(DimensionValue).order_by(DimensionValue.dimension_type_id, DimensionValue.value)
        )
        .scalars()
        .all()
    )
    values_by_type: dict[str, list[DimensionValue]] = {}
    for dimension_value in dimension_values:
        values_by_type.setdefault(dimension_value.dimension_type_id, []).append(dimension_value)
    companies = database.session.execute(database.select(Entity).order_by(Entity.name)).scalars().all()
    return render_template(
        "admin/dimension_values.html",
        dimension_types=dimension_types,
        active_dimension_types=[dimension_type for dimension_type in dimension_types if dimension_type.is_active],
        values_by_type=values_by_type,
        companies=companies,
        titulo=_("Dimensiones Analíticas"),
    )


@admin.route("/settings/dimensions/values/<value_id>/toggle", methods=["POST"])
@login_required
@modulo_activo("admin")
def alternar_valor_dimension(value_id: str):
    """Activa o desactiva un valor de dimensión analítica."""
    _require_system_admin()
    dimension_value = database.session.get(DimensionValue, value_id)
    if not dimension_value:
        abort(404)
    dimension_value.is_active = not dimension_value.is_active
    database.session.commit()
    flash(_("Estado del valor de dimensión actualizado correctamente."), "success")
    return redirect(url_for(ADMIN_LISTA_DIMENSIONES))


@admin.route("/settings/dimensions/types/<dimension_type_id>/toggle", methods=["POST"])
@login_required
@modulo_activo("admin")
def alternar_tipo_dimension(dimension_type_id: str):
    """Activa o desactiva un tipo de dimensión analítica."""
    _require_system_admin()
    dimension_type = database.session.get(DimensionType, dimension_type_id)
    if not dimension_type:
        abort(404)
    dimension_type.is_active = not dimension_type.is_active
    database.session.commit()
    flash(_("Estado del tipo de dimensión actualizado correctamente."), "success")
    return redirect(url_for(ADMIN_LISTA_DIMENSIONES))


@admin.route("/settings/tax-rules/<rule_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def editar_regla_fiscal(rule_id: str):
    """Edita una regla fiscal."""
    _require_system_admin()
    rule = get_tax_rule(rule_id)
    if rule is None:
        abort(404)
    assert rule is not None
    form_state = None
    if request.method == "POST":
        try:
            update_tax_rule(rule, request.form)
            database.session.commit()
        except TaxRuleServiceError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
            form_state = _tax_rule_form_state(rule, request.form)
        else:
            flash(_("Regla fiscal actualizada correctamente."), "success")
            return redirect(url_for("admin.editar_regla_fiscal", rule_id=rule.id))
    rules = list_tax_rules()
    accounts = database.session.execute(database.select(Accounts).order_by(Accounts.entity, Accounts.code)).scalars().all()
    account_labels = {str(account.id): f"{account.code} - {account.name}" for account in accounts}
    return render_template(
        "admin/tax_rules.html",
        rules=rules,
        editing_rule=form_state or rule,
        show_form=True,
        rule_currencies={listed_rule.id: listed_rule.currency or "" for listed_rule in rules},
        accounts=accounts,
        account_labels=account_labels,
    )


@admin.route("/settings/tax-rules/<rule_id>/deactivate", methods=["POST"])
@login_required
@modulo_activo("admin")
def desactivar_regla_fiscal(rule_id: str):
    """Desactiva una regla fiscal sin borrar su evidencia histórica."""
    _require_system_admin()
    rule = get_tax_rule(rule_id)
    if rule is None:
        abort(404)
    assert rule is not None
    deactivate_tax_rule(rule)
    database.session.commit()
    flash(_("Regla fiscal desactivada correctamente."), "success")
    return redirect(url_for("admin.lista_reglas_fiscales"))


@admin.route("/settings/ledger-mapping-rules", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_reglas_mapeo_libros():
    """Administra reglas activas de sustitución de cuentas por libro."""
    _require_system_admin()
    if request.method == "POST":
        try:
            create_ledger_mapping_rule(
                source_book=request.form.get("source_book") or "",
                target_book=request.form.get("target_book") or "",
                source_account_id=request.form.get("source_account_id") or "",
                target_account_id=request.form.get("target_account_id") or "",
                description=request.form.get("description") or None,
            )
        except LedgerMappingError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
        else:
            flash(_("Regla de mapeo creada correctamente."), "success")
            return redirect(url_for("admin.lista_reglas_mapeo_libros"))
    books = (
        database.session.execute(database.select(Book).order_by(Book.entity, Book.is_primary.desc(), Book.code))
        .scalars()
        .all()
    )
    accounts = database.session.execute(database.select(Accounts).order_by(Accounts.entity, Accounts.code)).scalars().all()
    return render_template(
        "admin/ledger_mapping_rules.html",
        rules=list_ledger_mapping_rules(),
        books=books,
        accounts=accounts,
    )


@admin.route("/settings/ledger-mapping-rules/<rule_id>/deactivate", methods=["POST"])
@login_required
@modulo_activo("admin")
def desactivar_regla_mapeo_libros(rule_id: str):
    """Desactiva una regla sin borrar la configuración histórica."""
    _require_system_admin()
    try:
        deactivate_ledger_mapping_rule(rule_id)
    except LedgerMappingError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
    else:
        flash(_("Regla de mapeo desactivada correctamente."), "success")
    return redirect(url_for("admin.lista_reglas_mapeo_libros"))


def _crear_lista_precio_desde_form():
    """Crea una lista de precios desde el modal y responde con redirección."""
    company = request.form.get("company") or None
    currency = request.form.get("currency") or None
    if error := _price_list_reference_error(company, currency):
        flash(error, "danger")
        return redirect(url_for(ADMIN_LISTA_PRECIOS))
    price_list = PriceList(
        name=request.form.get("name") or "",
        currency=currency,
        company=company,
        is_buying=bool(request.form.get("is_buying")),
        is_selling=request.form.get("is_selling") is not None,
        is_default=bool(request.form.get("is_default")),
        is_active=request.form.get("is_active") is not None,
    )
    _require_price_list_company_access(price_list)
    if price_list.is_default and not price_list.is_active:
        flash(_("Una lista inactiva no puede ser predeterminada."), "danger")
        return redirect(url_for(ADMIN_LISTA_PRECIOS))
    if price_list.is_default and price_list.is_selling:
        from cacao_accounting.default_scope import lock_default_scope

        # Serializa la sustitución de la lista predeterminada por compañía.
        lock_default_scope("price_list_default", company, "selling")
    database.session.add(price_list)
    database.session.flush()
    if price_list.is_default and price_list.is_selling:
        _aplicar_lista_predeterminada_venta(price_list)
    database.session.commit()
    flash(_("Lista de precios creada correctamente."), "success")
    return redirect(url_for(ADMIN_LISTA_PRECIOS))


def _aplicar_lista_predeterminada_venta(price_list: PriceList) -> None:
    """Desmarca otras predeterminadas y propaga tarifas estándar positivas."""
    database.session.execute(
        database.update(PriceList)
        .where(PriceList.id != price_list.id, PriceList.company == price_list.company, PriceList.is_selling.is_(True))
        .values(is_default=False)
    )
    for item in database.session.execute(
        database.select(Item).where(
            Item.is_active.is_(True),
            Item.is_sale_item.is_(True),
            Item.standard_rate.is_not(None),
            # Una tarifa legacy negativa no puede convertirse en precio utilizable (#1741).
            Item.standard_rate >= 0,
        )
    ).scalars():
        database.session.add(
            ItemPrice(
                item_code=item.code,
                price_list_id=price_list.id,
                uom=item.sale_uom or item.default_uom,
                price=item.standard_rate,
            )
        )


def _listado_listas_precio() -> tuple[list[PriceList], int, int, int]:
    """Filtra, ordena y pagina las listas que el usuario puede gestionar."""
    price_lists = _editable_price_lists()
    search = (request.args.get("search") or "").strip().lower()
    kind = (request.args.get("kind") or "").strip().lower()
    company_filter = (request.args.get("company") or "").strip()
    if kind == "selling":
        price_lists = [price_list for price_list in price_lists if price_list.is_selling]
    elif kind == "buying":
        price_lists = [price_list for price_list in price_lists if price_list.is_buying]
    if company_filter:
        price_lists = [price_list for price_list in price_lists if price_list.company == company_filter]
    if search:
        price_lists = [
            price_list
            for price_list in price_lists
            if search in f"{price_list.name or ''} {price_list.company or ''} {price_list.currency or ''}".lower()
        ]
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    per_page = 20
    total = len(price_lists)
    total_pages = max((total + per_page - 1) // per_page, 1)
    return price_lists[(page - 1) * per_page : page * per_page], page, total, total_pages


@admin.route("/settings/price-lists", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_precios():
    """Administra listas de precios."""
    _require_price_list_editor()
    if request.method == "POST":
        return _crear_lista_precio_desde_form()
    price_lists, page, total, total_pages = _listado_listas_precio()
    return render_template(
        "admin/price_lists.html",
        price_lists=price_lists,
        titulo=_("Listas de Precios"),
        page=page,
        total=total,
        total_pages=total_pages,
    )


@admin.route("/settings/price-lists/<price_list_id>", methods=["POST"])
@login_required
@modulo_activo("admin")
def actualizar_lista_precio(price_list_id: str):
    """Actualiza una lista de precios existente desde el modal estándar."""
    _require_price_list_editor()
    price_list = database.session.get(PriceList, price_list_id)
    if price_list is None:
        abort(404)
    _require_price_list_company_access(price_list)
    _lock_item_price_list(price_list.id)
    database.session.expire(price_list)
    price_list = database.session.get(PriceList, price_list_id)
    if price_list is None:
        abort(404)
    _require_price_list_company_access(price_list)
    company = (request.form.get("company") or "").strip() or None
    currency = (request.form.get("currency") or "").strip() or None
    if error := _price_list_reference_error(company, currency):
        flash(error, "danger")
        return redirect(url_for(ADMIN_LISTA_PRECIOS))
    name = (request.form.get("edit_name") or request.form.get("name") or price_list.name or "").strip()
    if not name:
        flash(_("El nombre de la lista de precios es obligatorio."), "danger")
        return redirect(url_for(ADMIN_LISTA_PRECIOS))
    candidate = SimpleNamespace(
        company=company,
        is_buying=request.form.get("is_buying") is not None,
        is_selling=request.form.get("is_selling") is not None,
        is_default=request.form.get("is_default") is not None,
        is_active=request.form.get("is_active") is not None,
    )
    if not user_can_edit_price_list(candidate):  # type: ignore[arg-type]
        abort(403)
    if candidate.is_default and not candidate.is_active:
        flash(_("Una lista inactiva no puede ser predeterminada."), "danger")
        return redirect(url_for(ADMIN_LISTA_PRECIOS))
    if company != price_list.company or currency != price_list.currency:
        has_prices = database.session.execute(
            database.select(ItemPrice.id).filter_by(price_list_id=price_list.id).limit(1)
        ).scalar_one_or_none()
        if has_prices:
            flash(_("No se puede cambiar la compañía o moneda de una lista que ya tiene precios."), "danger")
            return redirect(url_for(ADMIN_LISTA_PRECIOS))
    if candidate.is_default and candidate.is_selling:
        from cacao_accounting.default_scope import lock_default_scope

        lock_default_scope("price_list_default", company, "selling")
    price_list.name = name
    price_list.company = company
    price_list.currency = currency
    price_list.is_buying = candidate.is_buying
    price_list.is_selling = candidate.is_selling
    price_list.is_default = candidate.is_default
    price_list.is_active = candidate.is_active
    if candidate.is_default and candidate.is_selling:
        database.session.execute(
            database.update(PriceList)
            .where(PriceList.id != price_list.id, PriceList.company == company, PriceList.is_selling.is_(True))
            .values(is_default=False)
        )
    database.session.commit()
    flash(_("Lista de precios actualizada correctamente."), "success")
    return redirect(url_for(ADMIN_LISTA_PRECIOS))


def _optional_non_negative_int(raw: str, label: str) -> int | None:
    """Convierte un entero opcional no negativo o explica el rechazo."""
    value = (raw or "").strip()
    if not value:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(_("%(label)s debe ser un número entero.") % {"label": label}) from exc
    if parsed < 0:
        raise ValueError(_("%(label)s no puede ser negativo.") % {"label": label})
    return parsed


def _payment_terms_form_payload() -> dict[str, object]:
    """Valida los campos editables del catálogo de condiciones de pago."""
    name = (request.form.get("name") or "").strip()
    if not name:
        raise ValueError(_("El nombre de la condición de pago es obligatorio."))
    due_days = _optional_non_negative_int(request.form.get("due_days") or "0", _("El plazo en días")) or 0
    discount_days = _optional_non_negative_int(request.form.get("discount_days") or "", _("Los días de descuento"))
    discount_raw = (request.form.get("discount_percent") or "").strip()
    discount_percent = None
    if discount_raw:
        try:
            discount_percent = Decimal(discount_raw).quantize(Decimal("0.01"))
        except InvalidOperation as exc:
            raise ValueError(_("El porcentaje de descuento no es válido.")) from exc
        if discount_percent < 0 or discount_percent > 100:
            raise ValueError(_("El porcentaje de descuento debe estar entre 0 y 100."))
    if (discount_days is None) != (discount_percent is None):
        raise ValueError(_("Los días y el porcentaje de descuento deben configurarse juntos."))
    return {
        "name": name,
        "description": (request.form.get("description") or "").strip() or None,
        "due_days": due_days,
        "discount_days": discount_days,
        "discount_percent": discount_percent,
        "is_active": request.form.get("is_active") is not None,
    }


def _payment_terms_name_taken(name: str, exclude_id: str | None) -> bool:
    """Comprueba la unicidad del nombre del catálogo."""
    query = database.select(PaymentTerms.id).where(PaymentTerms.name == name)
    if exclude_id:
        query = query.where(PaymentTerms.id != exclude_id)
    return database.session.execute(query.limit(1)).scalar_one_or_none() is not None


def _payment_terms_target(terms_id: str | None) -> PaymentTerms | None:
    """Carga la condición a editar y avisa si la referencia no existe."""
    if not terms_id:
        return None
    terms = database.session.get(PaymentTerms, terms_id)
    if terms is None:
        flash(_("La condición de pago seleccionada no existe."), "danger")
    return terms


def _save_payment_terms(terms: PaymentTerms | None, terms_id: str | None) -> str | None:
    """Guarda el formulario y devuelve la URL a la que redirigir."""
    try:
        values = _payment_terms_form_payload()
        if _payment_terms_name_taken(str(values["name"]), terms.id if terms else None):
            raise ValueError(_("Ya existe una condición de pago con ese nombre."))
        if terms is None:
            terms = PaymentTerms()
            database.session.add(terms)
        for field, value in values.items():
            setattr(terms, field, value)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash(str(exc), "danger")
        return url_for(ADMIN_CONDICIONES_PAGO, edit_id=terms_id) if terms_id else url_for(ADMIN_CONDICIONES_PAGO)
    flash(_("Condición de pago guardada correctamente."), "success")
    return url_for(ADMIN_CONDICIONES_PAGO)


def _toggle_payment_terms(terms: PaymentTerms | None) -> None:
    """Habilita o deshabilita una condición conservando su historial."""
    if terms is None:
        flash(_("La condición de pago seleccionada no existe."), "danger")
        return
    terms.is_active = not terms.is_active
    database.session.commit()
    flash(_("Estado de la condición de pago actualizado."), "success")


@admin.route("/settings/payment-terms", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def condiciones_pago():
    """Administra el catálogo de condiciones de pago de terceros."""
    _require_system_admin()
    terms_id = request.form.get("terms_id") or request.args.get("edit_id") or None
    terms = _payment_terms_target(terms_id)
    if terms_id and terms is None:
        return redirect(url_for(ADMIN_CONDICIONES_PAGO))
    if request.method == "POST":
        if (request.form.get("action") or "save") == "toggle":
            _toggle_payment_terms(terms)
            return redirect(url_for(ADMIN_CONDICIONES_PAGO))
        return redirect(_save_payment_terms(terms, terms_id) or url_for(ADMIN_CONDICIONES_PAGO))
    payment_terms = database.session.execute(database.select(PaymentTerms).order_by(PaymentTerms.name)).scalars().all()
    return render_template(
        "admin/payment_terms.html",
        payment_terms=payment_terms,
        editing=terms,
        titulo=_("Condiciones de Pago"),
    )


def _validated_item_price_references(item_code: str, uom: str | None) -> str | None:
    """Devuelve un mensaje si el artículo o la unidad de medida no están disponibles."""
    item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None:
        return _("El artículo seleccionado no existe.")
    if not item.is_active:
        return _("El artículo seleccionado no está activo.")
    if not uom:
        return None
    unidad = database.session.execute(database.select(UOM).filter_by(code=uom)).scalar_one_or_none()
    if unidad is None:
        return _("La unidad de medida seleccionada no existe.")
    if not unidad.is_active:
        return _("La unidad de medida seleccionada no está activa.")
    return None


def _item_price_criteria_match(candidate: Any, min_qty: Any, valid_from: Any, valid_upto: Any) -> bool:
    """Compara criterios efectivos con igualdad exacta para valores NULL."""
    return candidate.min_qty == min_qty and candidate.valid_from == valid_from and candidate.valid_upto == valid_upto


def _lock_item_price_list(price_list_id: str) -> None:
    """Serializa la validación y escritura de tarifas de una misma lista."""
    lock_price_list(price_list_id)


def _duplicate_item_price_error(
    price_list_id: str,
    item_code: str,
    uom: str | None,
    min_qty: Any,
    valid_from: Any,
    valid_upto: Any,
    *,
    exclude_id: str | None = None,
) -> str | None:
    """Rechaza tarifas contradictorias con criterios idénticos."""
    query = database.select(ItemPrice).filter_by(price_list_id=price_list_id, item_code=item_code).with_for_update()
    if uom is None:
        query = query.where(ItemPrice.uom.is_(None))
    else:
        query = query.filter_by(uom=uom)
    if exclude_id:
        query = query.where(ItemPrice.id != exclude_id)
    for candidate in database.session.execute(query).scalars().all():
        if _item_price_criteria_match(candidate, min_qty, valid_from, valid_upto):
            return _(MENSAJE_TARIFA_DUPLICADA)
    return None


def _crear_precio_item_desde_form():
    """Crea una tarifa de catálogo desde el modal estándar."""
    price_list = database.session.get(PriceList, request.form.get("price_list_id") or "")
    if not price_list:
        abort(404)
    _require_price_list_company_access(price_list)
    try:
        price_value = _decimal_form("price", non_negative=True, max_fractional_digits=MAX_CURRENCY_DECIMALS)
        min_qty = _decimal_form("min_qty", "0", max_fractional_digits=9)
        valid_from = _date_form("valid_from")
        valid_upto = _date_form("valid_upto")
    except ValueError as exc:
        flash(_(str(exc)), "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    if not price_value.is_finite():
        flash(_("El precio debe ser finito."), "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    item_code = request.form.get("item_code") or ""
    uom = request.form.get("uom") or None
    reference_error = _validated_item_price_references(item_code, uom)
    if reference_error:
        flash(reference_error, "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    # SQLite reserva el turno de escritura; PostgreSQL bloquea la lista.
    _lock_item_price_list(price_list.id)
    duplicate_error = _duplicate_item_price_error(
        request.form.get("price_list_id") or "", item_code, uom, min_qty, valid_from, valid_upto
    )
    if duplicate_error:
        database.session.rollback()
        flash(duplicate_error, "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    item_price = ItemPrice(
        item_code=item_code,
        price_list_id=request.form.get("price_list_id") or "",
        uom=uom,
        price=price_value,
        min_qty=min_qty,
        valid_from=valid_from,
        valid_upto=valid_upto,
    )
    database.session.add(item_price)
    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        flash(_(MENSAJE_TARIFA_DUPLICADA), "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    flash(_("Precio de item creado correctamente."), "success")
    return redirect(url_for(ADMIN_PRECIOS_ITEM))


def _precios_item_query(allowed_list_ids: set[str]) -> Any:
    """Construye la consulta filtrada de tarifas visibles."""
    query = (
        database.select(ItemPrice)
        .join(PriceList, PriceList.id == ItemPrice.price_list_id)
        .order_by(ItemPrice.item_code, PriceList.name)
    )
    query = query.where(ItemPrice.price_list_id.in_(allowed_list_ids)) if allowed_list_ids else query.where(database.false())
    requested_list = (request.args.get("price_list_id") or "").strip()
    if requested_list:
        query = query.where(ItemPrice.price_list_id == requested_list)
    search = (request.args.get("search") or "").strip()
    if search:
        pattern = f"%{search}%"
        query = query.where(
            database.or_(
                ItemPrice.item_code.ilike(pattern),
                ItemPrice.uom.ilike(pattern),
                PriceList.name.ilike(pattern),
            )
        )
    company_filter = (request.args.get("company") or "").strip()
    if company_filter:
        query = query.where(PriceList.company == company_filter)
    kind = (request.args.get("kind") or "").strip().lower()
    if kind == "selling":
        query = query.where(PriceList.is_selling.is_(True))
    elif kind == "buying":
        query = query.where(PriceList.is_buying.is_(True))
    return query


def _listar_precios_item_context() -> dict[str, Any]:
    """Prepara listas, filtros, nombres y paginación de la pantalla de precios."""
    editable_lists = _editable_price_lists()
    price_lists = [price_list for price_list in editable_lists if price_list.is_active]
    allowed_list_ids = {price_list.id for price_list in editable_lists}
    requested_list = (request.args.get("price_list_id") or "").strip()
    if requested_list and requested_list not in allowed_list_ids:
        abort(403)
    consulta = database.paginate(
        _precios_item_query(allowed_list_ids),
        page=max(request.args.get("page", 1, type=int) or 1, 1),
        max_per_page=20,
        count=True,
    )
    page_item_codes = {item_price.item_code for item_price in consulta.items}
    item_names = (
        {
            item.code: item.name
            for item in database.session.execute(database.select(Item).where(Item.code.in_(page_item_codes))).scalars()
        }
        if page_item_codes
        else {}
    )
    return {
        "item_prices": consulta.items,
        "consulta": consulta,
        "price_lists": price_lists,
        "item_names": item_names,
        "list_names": {price_list.id: price_list.name for price_list in editable_lists},
        "list_currencies": {price_list.id: price_list.currency or "" for price_list in editable_lists},
    }


@admin.route("/settings/item-prices", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def precios_item():
    """Administra precios por item."""
    _require_price_list_editor()
    if request.method == "POST":
        return _crear_precio_item_desde_form()
    return render_template("admin/item_prices.html", **_listar_precios_item_context(), titulo=_("Precios por Item"))


def _editable_price_lists() -> list[PriceList]:
    """Lista las listas de precios que el usuario actual puede editar."""
    return [
        price_list
        for price_list in database.session.execute(database.select(PriceList).order_by(PriceList.name)).scalars().all()
        if user_can_edit_price_list(price_list)
    ]


def _filtered_export_price_lists() -> list[PriceList]:
    """Aplica los filtros de la pantalla a las listas exportables."""
    price_lists = _editable_price_lists()
    requested_list = (request.args.get("price_list_id") or "").strip()
    if requested_list and requested_list not in {price_list.id for price_list in price_lists}:
        abort(403)
    if requested_list:
        price_lists = [price_list for price_list in price_lists if price_list.id == requested_list]
    company_filter = (request.args.get("company") or "").strip()
    if company_filter:
        price_lists = [price_list for price_list in price_lists if price_list.company == company_filter]
    kind = (request.args.get("kind") or "").strip().lower()
    if kind == "selling":
        price_lists = [price_list for price_list in price_lists if price_list.is_selling]
    elif kind == "buying":
        price_lists = [price_list for price_list in price_lists if price_list.is_buying]
    return price_lists


@admin.route("/settings/item-prices/export")
@login_required
@modulo_activo("admin")
def exportar_precios():
    """Descarga la plantilla de precios filtrada para edición masiva."""
    _require_price_list_editor()
    rows = export_price_rows(_filtered_export_price_lists(), request.args.get("search"))
    export_format = (request.args.get("format") or "xlsx").strip().lower()
    try:
        content, mimetype, filename = build_price_export(rows, export_format)
    except PriceImportError as exc:
        abort(400, description=str(exc))
    return send_file(BytesIO(content), mimetype=mimetype, as_attachment=True, download_name=filename)


@admin.route("/settings/item-prices/import/preview", methods=["POST"])
@login_required
@modulo_activo("admin")
def previsualizar_importacion_precios():
    """Valida y previsualiza una carga masiva sin escribir en la base."""
    _require_price_list_editor()
    archivo = request.files.get("file")
    if not archivo or not archivo.filename:
        flash(_("Debe seleccionar un archivo."), "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    content = archivo.read()
    editable_ids = {price_list.id for price_list in _editable_price_lists()}
    try:
        preview = preview_price_import(archivo.filename, content, editable_ids)
        _token, info = save_preview_upload(archivo.filename, content, session)
    except PriceImportError as exc:
        flash(str(exc), "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    info["fingerprint"] = preview["fingerprint"]
    session["price_import_preview"] = info
    return render_template(
        "admin/price_import_preview.html",
        titulo=_("Previsualizar importación de precios"),
        preview=preview,
        filename=archivo.filename,
    )


@admin.route("/settings/item-prices/import/confirm", methods=["POST"])
@login_required
@modulo_activo("admin")
def confirmar_importacion_precios():
    """Aplica la importación previsualizada si los datos no cambiaron."""
    _require_price_list_editor()
    pending = session.get("price_import_preview") or {}
    uploaded = load_preview_upload(session)
    if not uploaded:
        flash(_("No hay una importación de precios pendiente o la previsualización expiró."), "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    _token, filename, content = uploaded
    editable_ids = {price_list.id for price_list in _editable_price_lists()}
    try:
        fresh = preview_price_import(filename, content, editable_ids)
        if fresh["fingerprint"] != pending.get("fingerprint"):
            clear_preview_upload(session)
            flash(
                _("Los datos cambiaron desde la previsualización. Genere una nueva previsualización antes de aplicar."),
                "danger",
            )
            return redirect(url_for(ADMIN_PRECIOS_ITEM))
        result = apply_price_import(fresh)
    except PriceImportError as exc:
        flash(str(exc), "danger")
        return redirect(url_for(ADMIN_PRECIOS_ITEM))
    clear_preview_upload(session)
    flash(
        _("Importación completada: %(created)s creados, %(updated)s actualizados, %(unchanged)s iguales, %(errors)s errores.")
        % result,
        "success" if result["errors"] == 0 else "warning",
    )
    return redirect(url_for(ADMIN_PRECIOS_ITEM))


def _item_price_redirect_target(item_code: str) -> str:
    """Devuelve al detalle del articulo cuando el formulario proviene de alli."""
    item_detail_url = url_for("inventario.inventario_articulo", item_id=item_code)
    requested_target = (request.form.get("return_url") or "").strip()
    if requested_target == item_detail_url:
        return item_detail_url
    return url_for(ADMIN_PRECIOS_ITEM)


@admin.route("/settings/item-prices/<item_price_id>", methods=["POST"])
@login_required
@modulo_activo("admin")
def actualizar_precio_item(item_price_id: str):
    """Actualiza un precio de catálogo sin crear una segunda tarifa."""
    _require_price_list_editor()
    item_price = database.session.get(ItemPrice, item_price_id)
    if not item_price:
        abort(404)
    return_target = _item_price_redirect_target(item_price.item_code)
    price_list = database.session.get(PriceList, item_price.price_list_id)
    if not price_list:
        abort(404)
    _require_price_list_company_access(price_list)
    # #2370: la lista se bloquea antes de comparar la versión esperada. Si otra
    # solicitud cambió el precio mientras esta esperaba, la relectura bajo lock
    # debe detectar el conflicto incluso en la rama no-op (mismo valor enviado).
    _lock_item_price_list(price_list.id)
    # La fila se recarga bajo lock: los formularios abiertos antes de otro cambio
    # no deben reescribir precio ni criterios con valores desfasados.
    database.session.expire(item_price)
    item_price = database.session.execute(
        database.select(ItemPrice).filter_by(id=item_price_id).with_for_update()
    ).scalar_one_or_none()
    if item_price is None:
        abort(404)
    reference_error = _validated_item_price_references(item_price.item_code, item_price.uom)
    if reference_error:
        flash(reference_error, "danger")
        return redirect(return_target)
    try:
        price_value = _decimal_form("price", non_negative=True, max_fractional_digits=MAX_CURRENCY_DECIMALS)
    except ValueError as exc:
        flash(_(str(exc)), "danger")
        return redirect(return_target)
    if not price_value.is_finite():
        flash(_("El precio debe ser finito."), "danger")
        return redirect(return_target)
    expected_price = request.form.get("expected_price")
    if not expected_price or not expected_price.strip():
        flash(_("La versión del precio enviada no es válida."), "danger")
        return redirect(return_target)
    try:
        expected = Decimal(expected_price)
    except (InvalidOperation, ValueError):
        flash(_("La versión del precio enviada no es válida."), "danger")
        return redirect(return_target)
    if not expected.is_finite() or expected != item_price.price:
        flash(_("El precio cambió mientras editaba. Recargue la lista antes de guardar."), "danger")
        return redirect(return_target)
    duplicate_error = _duplicate_item_price_error(
        item_price.price_list_id,
        item_price.item_code,
        item_price.uom,
        item_price.min_qty,
        item_price.valid_from,
        item_price.valid_upto,
        exclude_id=item_price.id,
    )
    if duplicate_error:
        database.session.rollback()
        flash(duplicate_error, "danger")
        return redirect(return_target)
    # Transición atómica por versión: en SQLite FOR UPDATE no bloquea la fila y
    # dos POST con el mismo expected_price podrían perder una actualización.
    # El motor puede no informar filas encontradas cuando el UPDATE no cambia
    # el valor, así que guardar el mismo precio no debe interpretarse como conflicto.
    if price_value != expected:
        updated = database.session.execute(
            database.update(ItemPrice)
            .where(ItemPrice.id == item_price.id, ItemPrice.price == expected)
            .values(price=price_value)
        )
        if getattr(updated, "rowcount", 0) != 1:
            database.session.rollback()
            flash(_("El precio cambió mientras editaba. Recargue la lista antes de guardar."), "danger")
            return redirect(return_target)
    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        flash(_(MENSAJE_TARIFA_DUPLICADA), "danger")
        return redirect(return_target)
    flash(_("Precio de item actualizado correctamente."), "success")
    return redirect(return_target)


def _matching_config_form_is_complete(model: str) -> bool:
    """Valida en servidor todos los campos obligatorios del formulario de matching."""
    if request.form.get("config_form") != "complete":
        return False
    obligatorios = {
        "matching_type",
        "price_tolerance_type",
        "price_tolerance_value",
    }
    if model == "purchase":
        obligatorios.update({"qty_tolerance_type", "qty_tolerance_value"})
        booleanos = {
            "require_purchase_order",
            "bridge_account_required",
            "auto_reconcile",
            "allow_price_difference",
            "apply_advances_automatically",
        }
    else:
        booleanos = {"require_sales_order", "allow_price_difference"}
    if any(not str(request.form.get(campo) or "").strip() for campo in obligatorios | booleanos):
        return False
    # La casilla omitida se representa con ``_no``; así un False intencional
    # es indistinguible de un campo no enviado y el POST se rechaza.
    return all(request.form.get(campo) in {"on", "_no"} for campo in booleanos)


def _save_purchase_matching_config(company: str, *, apply_advances_automatically: bool):
    """Crea o actualiza la configuración de matching de compras desde el formulario."""
    from cacao_accounting.compras.purchase_reconciliation_service import seed_matching_config_for_company
    from cacao_accounting.matching_config_service import update_matching_config

    config = database.session.execute(database.select(PurchaseMatchingConfig).filter_by(company=company)).scalar_one_or_none()
    if config is None:
        seed_matching_config_for_company(company)
        database.session.flush()
    defaults = get_company_default_accounts(company)
    companion = None
    if defaults is None or bool(defaults.apply_advances_automatically) != apply_advances_automatically:
        companion = {"apply_advances_automatically": apply_advances_automatically}
    return update_matching_config(
        "purchase",
        company,
        {
            "matching_type": request.form.get("matching_type") or "3-way",
            "price_tolerance_type": request.form.get("price_tolerance_type") or "percentage",
            "price_tolerance_value": _decimal_form("price_tolerance_value"),
            "qty_tolerance_type": request.form.get("qty_tolerance_type") or "percentage",
            "qty_tolerance_value": _decimal_form("qty_tolerance_value"),
            "require_purchase_order": request.form.get("require_purchase_order") == "on",
            "bridge_account_required": request.form.get("bridge_account_required") == "on",
            "auto_reconcile": request.form.get("auto_reconcile") == "on",
            "allow_price_difference": request.form.get("allow_price_difference") == "on",
        },
        companion_changes=companion,
    )


@admin.route("/settings/purchase-reconciliation", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def config_conciliacion_compras():
    """Administra la configuracion de conciliacion de compras por compania."""
    _require_system_admin()
    from cacao_accounting.database import Entity

    companies = database.session.execute(database.select(Entity).order_by(Entity.code)).scalars().all()
    selected_company = request.args.get("company") or ""
    selected_config = None
    selected_advances = False
    if selected_company:
        selected_config = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company=selected_company)
        ).scalar_one_or_none()
        cuenta_default = get_company_default_accounts(selected_company)
        selected_advances = bool(cuenta_default.apply_advances_automatically) if cuenta_default else False

    if request.method == "POST":
        company = request.form.get("company") or ""
        if not company:
            flash(_(DEBE_SELECCIONAR_COMPANIA_MSG), "danger")
            return redirect(url_for(ADMIN_CONFIG_CONCILIACION_COMPRAS))
        if not _matching_config_form_is_complete("purchase"):
            flash(_("El formulario de configuración de matching está incompleto; no se guardaron cambios."), "danger")
            return redirect(url_for(ADMIN_CONFIG_CONCILIACION_COMPRAS, company=company))

        try:
            pending = _save_purchase_matching_config(
                company,
                apply_advances_automatically=request.form.get("apply_advances_automatically") == "on",
            )
        except ValueError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
            return redirect(url_for(ADMIN_CONFIG_CONCILIACION_COMPRAS, company=company))
        database.session.commit()
        if isinstance(pending, ApprovalRequest):
            flash(
                _("Los cambios de matching y anticipos quedaron pendientes de aprobación independiente."),
                "warning",
            )
        else:
            flash(_("Configuración de conciliación de compras guardada correctamente."), "success")
        return redirect(url_for(ADMIN_CONFIG_CONCILIACION_COMPRAS, company=company))

    configs = (
        database.session.execute(database.select(PurchaseMatchingConfig).order_by(PurchaseMatchingConfig.company))
        .scalars()
        .all()
    )
    default_accounts = (
        database.session.execute(database.select(CompanyDefaultAccount).order_by(CompanyDefaultAccount.company))
        .scalars()
        .all()
    )
    advance_settings = {config.company: bool(config.apply_advances_automatically) for config in default_accounts}

    return render_template(
        "admin/purchase_reconciliation_config.html",
        configs=configs,
        companies=companies,
        advance_settings=advance_settings,
        selected_company=selected_company,
        selected_config=selected_config,
        selected_advances=selected_advances,
        titulo=_("Configuración de Conciliación de Compras"),
    )


@admin.route("/settings/purchase-sourcing", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def config_abastecimiento_compras():
    """Administra las reglas globales del comparativo de ofertas."""
    _require_system_admin()
    if request.method == "POST":
        try:
            minimum = int(request.form.get("minimum_offers") or "2")
        except (TypeError, ValueError):
            flash(_("El mínimo de ofertas debe ser un número entero."), "danger")
            return redirect(url_for("admin.config_abastecimiento_compras"))
        try:
            set_purchase_sourcing_config(bool(request.form.get("require_comparison")), minimum)
            database.session.commit()
            flash(_("Configuración de abastecimiento guardada correctamente."), "success")
        except ValueError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
        return redirect(url_for("admin.config_abastecimiento_compras"))
    return render_template(
        "admin/purchase_sourcing_config.html",
        config=get_purchase_sourcing_config(),
        titulo=_("Configuración de Abastecimiento"),
    )


@admin.route("/settings/sales-matching", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def config_conciliacion_ventas():
    """Administra la configuracion de matching de ventas por compania."""
    _require_system_admin()

    companies = database.session.execute(database.select(Entity).order_by(Entity.code)).scalars().all()
    selected_company = request.args.get("company") or ""
    selected_config = None
    if selected_company:
        selected_config = database.session.execute(
            database.select(SalesMatchingConfig).filter_by(company=selected_company)
        ).scalar_one_or_none()

    if request.method == "POST":
        company = request.form.get("company") or ""
        if not company:
            flash(_(DEBE_SELECCIONAR_COMPANIA_MSG), "danger")
            return redirect(url_for(ADMIN_CONFIG_CONCILIACION_VENTAS))
        if not _matching_config_form_is_complete("sales"):
            flash(_("El formulario de configuración de matching está incompleto; no se guardaron cambios."), "danger")
            return redirect(url_for(ADMIN_CONFIG_CONCILIACION_VENTAS, company=company))

        config = database.session.execute(database.select(SalesMatchingConfig).filter_by(company=company)).scalar_one_or_none()
        if config is None:
            config = SalesMatchingConfig(company=company)
            database.session.add(config)
            database.session.flush()

        from cacao_accounting.matching_config_service import update_matching_config

        try:
            pending = update_matching_config(
                "sales",
                company,
                {
                    "matching_type": request.form.get("matching_type") or "3-way",
                    "price_tolerance_type": request.form.get("price_tolerance_type") or "percentage",
                    "price_tolerance_value": _decimal_form("price_tolerance_value"),
                    "require_sales_order": request.form.get("require_sales_order") == "on",
                    "allow_price_difference": request.form.get("allow_price_difference") == "on",
                    "allow_invoice_without_stock": request.form.get("allow_invoice_without_stock") == "on",
                },
            )
        except ValueError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
            return redirect(url_for(ADMIN_CONFIG_CONCILIACION_VENTAS, company=company))
        database.session.commit()
        if isinstance(pending, ApprovalRequest):
            flash(
                _("El cambio de configuración de matching quedó pendiente de aprobación independiente."),
                "warning",
            )
        else:
            flash(_("Configuración de conciliación de ventas guardada correctamente."), "success")
        return redirect(url_for(ADMIN_CONFIG_CONCILIACION_VENTAS, company=company))

    configs = (
        database.session.execute(database.select(SalesMatchingConfig).order_by(SalesMatchingConfig.company)).scalars().all()
    )

    return render_template(
        "admin/sales_matching_config.html",
        configs=configs,
        companies=companies,
        selected_company=selected_company,
        selected_config=selected_config,
        titulo=_("Configuración de Conciliación de Ventas"),
    )


@admin.route("/settings/budget-control", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def config_control_presupuestario():
    """Administra la configuración de control presupuestario por compañía."""
    _require_system_admin()
    if is_desktop_mode():
        abort(403)
    from cacao_accounting.setup.repository import get_setup_value, set_setup_value

    companies = database.session.execute(database.select(Entity).order_by(Entity.code)).scalars().all()
    selected_company = request.values.get("company") or (companies[0].code if companies else "")

    if request.method == "POST":
        company = request.form.get("company") or ""
        if not company:
            flash(_("Debe seleccionar una compañía."), "danger")
            return redirect(url_for(ADMIN_CONTROL_PRESUPUESTARIO_ENDPOINT))

        enabled = request.form.get("enabled") == "on"
        action = request.form.get("action_on_exceeded") or "notify"

        if action not in BUDGET_CONTROL_VALID_ACTIONS:
            flash(_("Política de control presupuestario no válida."), "danger")
            return redirect(url_for(ADMIN_CONTROL_PRESUPUESTARIO_ENDPOINT, company=company))

        set_setup_value(f"budget_control_enabled_{company}", "1" if enabled else "0")
        set_setup_value(f"budget_control_action_{company}", action)

        database.session.commit()
        flash(_("Configuración de control presupuestario guardada correctamente."), "success")
        return redirect(url_for(ADMIN_CONTROL_PRESUPUESTARIO_ENDPOINT, company=company))

    enabled_val = get_setup_value(f"budget_control_enabled_{selected_company}", "0") == "1"
    action_val = get_setup_value(f"budget_control_action_{selected_company}", "notify")

    configs_list = []
    for comp in companies:
        c_enabled = get_setup_value(f"budget_control_enabled_{comp.code}", "0") == "1"
        c_action = get_setup_value(f"budget_control_action_{comp.code}", "notify")
        configs_list.append(
            {
                "company": comp.code,
                "enabled": c_enabled,
                "action": c_action,
            }
        )

    return render_template(
        "admin/budget_control_config.html",
        companies=companies,
        selected_company=selected_company,
        enabled=enabled_val,
        action=action_val,
        configs=configs_list,
        titulo=_("Control Presupuestario"),
    )


@admin.route("/settings/default-accounts", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def cuentas_predeterminadas():
    """Administra cuentas contables predeterminadas por compania."""
    _require_system_admin()
    companies = database.session.execute(database.select(Entity).order_by(Entity.code)).scalars().all()
    selected_company = request.form.get("company") or request.args.get("company") or (companies[0].code if companies else "")

    if request.method == "POST":
        action = request.form.get("action") or "save"
        if not selected_company:
            flash(_(DEBE_SELECCIONAR_COMPANIA_MSG), "danger")
            return redirect(url_for(CUENTAS_PREDETERMINADAS))

        if action == "delete":
            abort(400)

        values = {field: request.form.get(field) or None for field in DEFAULT_ACCOUNT_FIELDS}
        try:
            previous_config = get_company_default_accounts(selected_company)
            before = (
                {field: getattr(previous_config, field) for field in (*DEFAULT_ACCOUNT_FIELDS, "apply_advances_automatically")}
                if previous_config is not None
                else None
            )
            # Do not flush a partially updated configuration between account
            # lookups: the sensitive-model audit records one complete change.
            with database.session.no_autoflush:
                config = upsert_company_default_accounts(selected_company, values)
                config.apply_advances_automatically = bool(request.form.get("apply_advances_automatically"))
            database.session.flush()
            _audit_default_accounts_without_internal_controls(config, before)
        except DefaultAccountError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
            return redirect(url_for(CUENTAS_PREDETERMINADAS, company=selected_company))
        database.session.commit()
        flash(_("Cuentas predeterminadas guardadas correctamente."), "success")
        return redirect(url_for(CUENTAS_PREDETERMINADAS, company=selected_company))

    config = get_company_default_accounts(selected_company) if selected_company else None
    configs = (
        database.session.execute(database.select(CompanyDefaultAccount).order_by(CompanyDefaultAccount.company))
        .scalars()
        .all()
    )
    configured_counts = {
        cfg.company: sum(1 for field in DEFAULT_ACCOUNT_FIELDS if getattr(cfg, field, None)) for cfg in configs
    }

    return render_template(
        "admin/default_accounts.html",
        companies=companies,
        configs=configs,
        configured_counts=configured_counts,
        definitions=DEFAULT_ACCOUNT_DEFINITIONS,
        rows=default_account_rows(config),
        selected_company=selected_company,
        config=config,
        titulo=_("Cuentas por defecto"),
    )


def _audit_default_accounts_without_internal_controls(config: CompanyDefaultAccount, before: dict[str, Any] | None) -> None:
    """Record the configuration once when automatic sensitive auditing is disabled."""
    from cacao_accounting.audit_trail_service import log_create, log_update
    from cacao_accounting.internal_control_service import _enabled

    if _enabled():
        return
    after = {field: getattr(config, field) for field in (*DEFAULT_ACCOUNT_FIELDS, "apply_advances_automatically")}
    if before is None:
        log_create(config)
    elif before != after:
        log_update(config, before, after)


def _handle_user_toggle(user_id: str):
    """Procesa el cambio de estado de un usuario preservando al último administrador."""
    if not _acquire_last_admin_lock(user_id):
        flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
        return redirect(url_for(LISTA_USUARIOS))
    usuario = _obtener_usuario(user_id)
    if usuario is None:
        database.session.rollback()
        flash(str(USUARIO_NO_ENCONTRADO), "danger")
        return redirect(url_for(LISTA_USUARIOS))
    nuevo_estado = not bool(usuario.active)
    if _would_leave_no_admin(usuario, active=nuevo_estado, classification=usuario.classification):
        database.session.rollback()
        flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
        return redirect(url_for(LISTA_USUARIOS))
    _set_user_active(usuario, nuevo_estado)
    if not _commit_last_admin_transition():
        flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
        return redirect(url_for(LISTA_USUARIOS))
    estado = _("habilitado") if usuario.active else _("deshabilitado")
    flash(_("Usuario %(user)s %(status)s correctamente.") % {"user": usuario.user, "status": estado}, "success")
    return redirect(url_for(LISTA_USUARIOS))


@admin.route("/settings/users", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def lista_usuarios():
    """Administra los usuarios del sistema."""
    _require_system_admin()
    if request.method == "POST":
        user_id = request.form.get("user_id")
        action = request.form.get("action")

        if action == "toggle" and user_id:
            return _handle_user_toggle(user_id)

        usuario = _obtener_usuario(user_id) if user_id else None
        if usuario is None:
            flash(str(USUARIO_NO_ENCONTRADO), "danger")
            return redirect(url_for(LISTA_USUARIOS))

    usuarios = database.session.execute(database.select(User).order_by(User.user)).scalars().all()
    roles_por_usuario = {
        usuario.id: ", ".join([rol.name for rol in _obtener_roles_por_usuario(usuario.id)]) for usuario in usuarios
    }

    return render_template(
        "admin/usuarios.html",
        usuarios=usuarios,
        roles_por_usuario=roles_por_usuario,
        can_create_user=_can_create_user(),
    )


@admin.route("/settings/users/new", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def crear_usuario():
    """Crea un nuevo usuario en el sistema."""
    _require_system_admin()
    if not _can_create_user():
        if request.method == "POST":
            abort(403)
        flash(str(DESKTOP_SINGLE_ADMIN_MESSAGE), "danger")
        return redirect(url_for(LISTA_USUARIOS))

    form = UserCreateForm()
    _populate_portal_choices(form)
    if form.validate_on_submit() and _validate_portal_fields(form) and _validar_creacion_usuario(form):
        nuevo_usuario = _crear_usuario_desde_form(form)
        database.session.add(nuevo_usuario)
        try:
            database.session.commit()
        except IntegrityError:
            database.session.rollback()
            if not _user_email_is_taken(form.e_mail.data):
                raise
            form.e_mail.errors.append(_("El correo electrónico ya está en uso."))
        else:
            flash(_("Usuario creado correctamente."), "success")
            return redirect(url_for(LISTA_USUARIOS))

    return render_template(
        "admin/usuario_form.html",
        form=form,
        titulo=_("Crear Usuario"),
        accion=_("Nuevo Usuario"),
        tiene_clave=True,
    )


@admin.route("/settings/users/<string:user_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def editar_usuario(user_id: str):
    """Edita los datos básicos de un usuario."""
    _require_system_admin()
    usuario = _obtener_usuario(user_id)
    if usuario is None:
        flash(str(USUARIO_NO_ENCONTRADO), "danger")
        return redirect(url_for(LISTA_USUARIOS))

    form = UserEditForm(obj=usuario, data={"usuario": usuario.user})
    _populate_portal_choices(form)
    if form.validate_on_submit() and _validate_portal_fields(form):
        if not _acquire_last_admin_lock(user_id):
            flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
            return redirect(url_for(LISTA_USUARIOS))
        database.session.refresh(usuario)
        email_changed = normalize_user_email(form.e_mail.data) != normalize_user_email(usuario.e_mail)
        if _apply_user_edit(form, usuario):
            try:
                committed = _commit_last_admin_transition()
            except IntegrityError:
                database.session.rollback()
                if not email_changed or not _user_email_is_taken(form.e_mail.data, exclude_user_id=usuario.id):
                    raise
                form.e_mail.errors.append(_("El correo electrónico ya está en uso."))
            else:
                if not committed:
                    flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
                    return redirect(url_for(LISTA_USUARIOS))
                flash(_("Usuario actualizado correctamente."), "success")
                return redirect(url_for(LISTA_USUARIOS))
        database.session.rollback()

    return render_template(
        "admin/usuario_form.html",
        form=form,
        titulo=_("Editar Usuario"),
        accion=_("Actualizar Usuario"),
        usuario=usuario,
        tiene_clave=False,
    )


@admin.route("/settings/users/<string:user_id>/roles", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def usuario_roles(user_id: str):
    """Asigna roles a un usuario."""
    _require_system_admin()
    usuario = _obtener_usuario(user_id)
    if usuario is None:
        flash(str(USUARIO_NO_ENCONTRADO), "danger")
        return redirect(url_for(LISTA_USUARIOS))

    if usuario.classification in ("customer", "supplier"):
        flash(_("Solo los usuarios de tipo 'system' pueden tener roles de acceso."), "warning")
        return redirect(url_for(LISTA_USUARIOS))

    roles = _obtener_roles_disponibles()
    form = UserRoleForm()
    form.roles.choices = [(rol.id, rol.name) for rol in roles]

    if request.method == "GET":
        form.roles.data = [rol.id for rol in _obtener_roles_por_usuario(usuario.id)]

    if form.validate_on_submit():
        seleccionado = {rol_id for rol_id in (form.roles.data or []) if rol_id}
        if not _acquire_last_admin_lock(usuario.id):
            flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
            return redirect(url_for(LISTA_USUARIOS))
        database.session.refresh(usuario)
        if _would_leave_no_admin(
            usuario,
            active=bool(usuario.active),
            classification=usuario.classification,
            role_ids=seleccionado,
        ):
            database.session.rollback()
            flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
            return redirect(url_for(LISTA_USUARIOS))
        from cacao_accounting.auth.roles import replace_user_roles

        try:
            replace_user_roles(usuario.id, seleccionado)
        except ValueError as exc:
            database.session.rollback()
            flash(str(exc), "danger")
            return redirect(url_for(LISTA_USUARIOS))
        if not _commit_last_admin_transition():
            flash(str(LAST_ADMIN_REQUIRED_MESSAGE), "danger")
            return redirect(url_for(LISTA_USUARIOS))
        flash(_("Roles actualizados correctamente."), "success")
        return redirect(url_for(LISTA_USUARIOS))

    return render_template(
        "admin/usuario_roles.html",
        form=form,
        usuario=usuario,
    )


@admin.route("/settings/users/<string:user_id>/companies", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def usuario_companias(user_id: str):
    """Asigna el alcance de compañías a un usuario interno en Cloud."""
    _require_system_admin()
    if is_desktop_mode():
        abort(403)
    usuario = _obtener_usuario(user_id)
    if usuario is None:
        flash(str(USUARIO_NO_ENCONTRADO), "danger")
        return redirect(url_for(LISTA_USUARIOS))
    if usuario.classification in ("customer", "supplier"):
        flash(_("Solo los usuarios internos pueden tener compañías asignadas."), "warning")
        return redirect(url_for(LISTA_USUARIOS))

    form = UserCompanyAccessForm()
    companies = (
        database.session.execute(database.select(Entity).where(Entity.enabled.is_(True)).order_by(Entity.code)).scalars().all()
    )
    form.companies.choices = [
        (company.code, f"{company.code} - {company.name or company.company_name}") for company in companies
    ]
    if request.method == "GET":
        form.companies.data = list(
            database.session.execute(
                database.select(UserCompanyAccess.company_code)
                .where(UserCompanyAccess.user_id == usuario.id)
                .order_by(UserCompanyAccess.company_code)
            ).scalars()
        )
    if form.validate_on_submit():
        selected = set(form.companies.data or [])
        try:
            replace_user_company_access(usuario.id, selected)
        except ValueError as exc:
            database.session.rollback()
            flash(str(exc), "danger")
            return render_template("admin/usuario_companias.html", form=form, usuario=usuario)
        flash(_("Compañías actualizadas correctamente."), "success")
        return redirect(url_for(LISTA_USUARIOS))
    return render_template("admin/usuario_companias.html", form=form, usuario=usuario)


@admin.route("/settings/users/<string:user_id>/password", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def usuario_password(user_id: str):
    """Cambia la contraseña de un usuario."""
    _require_system_admin()
    usuario = _obtener_usuario(user_id)
    if usuario is None:
        flash(str(USUARIO_NO_ENCONTRADO), "danger")
        return redirect(url_for(LISTA_USUARIOS))

    form = UserPasswordForm()
    if form.validate_on_submit():
        if not helpers.validar_clave_segura(form.password.data):
            form.password.errors.append(
                _("Contraseña muy débil. Use al menos 8 caracteres, mayúsculas, minúsculas, números y símbolos.")
            )
        else:
            usuario.password = proteger_passwd(form.password.data)
            helpers.revocar_credenciales_usuario(usuario)
            database.session.commit()
            flash(_("Contraseña actualizada correctamente."), "success")
            return redirect(url_for(LISTA_USUARIOS))

    return render_template(
        "admin/usuario_password.html",
        form=form,
        usuario=usuario,
    )


@admin.route("/settings/roles")
@login_required
@modulo_activo("admin")
def lista_roles():
    """Lista los roles disponibles en el sistema."""
    _require_system_admin()
    roles = database.session.execute(database.select(Roles).order_by(Roles.name)).scalars().all()
    return render_template("admin/roles.html", roles=roles)


@admin.route("/settings/roles/new", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def crear_rol():
    """Crea un nuevo rol."""
    _require_system_admin()
    form = RoleForm()
    if form.validate_on_submit():
        existe_rol = database.session.execute(database.select(Roles).filter_by(name=form.name.data)).scalar_one_or_none()
        if existe_rol is not None:
            form.name.errors.append(_("El nombre del rol ya está en uso."))
        else:
            nuevo_rol = Roles(name=form.name.data, note=form.note.data or "")
            database.session.add(nuevo_rol)
            database.session.commit()
            flash(_("Rol creado correctamente."), "success")
            return redirect(url_for(LISTA_ROLES))

    return render_template(
        "admin/rol_form.html",
        form=form,
        titulo=_("Crear Rol"),
        accion=_("Guardar rol"),
    )


@admin.route("/settings/roles/<string:role_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def editar_rol(role_id: str):
    """Edita un rol existente."""
    _require_system_admin()
    rol = _obtener_rol(role_id)
    if rol is None:
        flash(_("Rol no encontrado."), "danger")
        return redirect(url_for(LISTA_ROLES))

    form = RoleForm(obj=rol)
    if form.validate_on_submit():
        existe_rol = database.session.execute(
            database.select(Roles).filter(Roles.name == form.name.data).filter(Roles.id != rol.id)
        ).scalar_one_or_none()
        if existe_rol is not None:
            form.name.errors.append(_("El nombre del rol ya está en uso."))
        else:
            rol.name = form.name.data
            rol.note = form.note.data or ""
            database.session.commit()
            flash(_("Rol actualizado correctamente."), "success")
            return redirect(url_for(LISTA_ROLES))

    return render_template(
        "admin/rol_form.html",
        form=form,
        titulo=_("Editar Rol"),
        accion=_("Actualizar rol"),
        rol=rol,
    )


_PERMISOS_ACCIONES = [
    ("access", _l("Acceso")),
    ("update", _l("Actualizar")),
    ("set_null", _l("Anular")),
    ("approve", _l("Autorizar")),
    ("bi", _l("BI")),
    ("close", _l("Cerrar")),
    ("setup", _l("Configurar")),
    ("view", _l("Consultar")),
    ("create", _l("Crear")),
    ("edit", _l("Editar")),
    ("delete", _l("Eliminar")),
    ("import_", _l("Importar")),
    ("report", _l("Reportes")),
    ("request", _l("Solicitar")),
    ("validate", _l("Validar")),
]


def _rol_permiso_kwargs(role_id, modulo, acciones, ranks, rangos_existentes):
    """Build the RolesAccess kwargs for a module, or None when there is nothing to store."""
    permiso_kwargs = {"rol_id": role_id, "module_id": modulo.id}
    for accion, _label in acciones:
        permiso_kwargs[accion] = request.form.get(f"perm_{modulo.id}_{accion}") == "on"
    rank = ranks[modulo.id] if not is_desktop_mode() else rangos_existentes.get(modulo.id)
    permiso_kwargs["approval_rank"] = int(rank) if rank else None
    if permiso_kwargs["approval_rank"] or any(permiso_kwargs[action] for action, _label in acciones):
        return permiso_kwargs
    return None


def _save_rol_permisos(role_id, modulos, acciones, rangos_existentes) -> bool:
    """Persist submitted permissions; return True when the request was a handled POST."""
    if request.method != "POST":
        return False
    ranks = {modulo.id: request.form.get(f"rank_{modulo.id}", "") for modulo in modulos}
    if any(value not in {"", "1", "2", "3"} for value in ranks.values()):
        abort(400)
    from cacao_accounting.internal_control_service import role_access_transition

    existing_permissions = _obtener_permisos_por_rol(role_id, for_update=True)
    with role_access_transition(*existing_permissions):
        for row in existing_permissions:
            database.session.delete(row)
        for modulo in modulos:
            permiso_kwargs = _rol_permiso_kwargs(role_id, modulo, acciones, ranks, rangos_existentes)
            if permiso_kwargs is not None:
                database.session.add(RolesAccess(**permiso_kwargs))
        database.session.commit()
    flash(_("Permisos del rol actualizados correctamente."), "success")
    return True


@admin.route("/settings/roles/<string:role_id>/permissions", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def rol_permisos(role_id: str):
    """Asigna permisos a un rol por módulo."""
    _require_system_admin()
    # El bloqueo precede a la lectura de RolesAccess para que cada reemplazo
    # parta de la matriz confirmada por el reemplazo anterior.
    rol = _obtener_rol(role_id, for_update=request.method == "POST")
    if rol is None:
        flash(_("Rol no encontrado."), "danger")
        return redirect(url_for(LISTA_ROLES))

    modulos = _obtener_modulos_disponibles()
    acciones = _PERMISOS_ACCIONES
    reemplazando_permisos = request.method == "POST"
    permisos_existentes = {
        perm.module_id: {accion: getattr(perm, accion, False) for accion, _label in acciones}
        for perm in _obtener_permisos_por_rol(role_id, for_update=reemplazando_permisos)
    }

    rangos_existentes = {
        perm.module_id: perm.approval_rank for perm in _obtener_permisos_por_rol(role_id, for_update=reemplazando_permisos)
    }
    if _save_rol_permisos(role_id, modulos, acciones, rangos_existentes):
        return redirect(url_for(LISTA_ROLES))

    return render_template(
        "admin/rol_permisos.html",
        rol=rol,
        modulos=modulos,
        permisos_existentes=permisos_existentes,
        rangos_existentes=rangos_existentes,
        acciones=acciones,
    )


@admin.route("/settings/approval-matrix", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def config_approval_matrix():
    """Administra la matriz de aprobación de documentos por compañía."""
    _require_system_admin()
    if is_desktop_mode():
        abort(403)
    from cacao_accounting.setup.repository import get_setup_value, set_setup_value

    companies = database.session.execute(database.select(Entity).order_by(Entity.code)).scalars().all()
    selected_company = request.values.get("company") or (companies[0].code if companies else "")

    redirect_response = _handle_approval_matrix_post(set_setup_value, selected_company)
    if redirect_response is not None:
        return redirect_response

    global_enabled = get_setup_value(f"approval_engine_enabled_{selected_company}", "0") == "1"
    require_different_approver = get_setup_value(f"approval_require_different_approver_{selected_company}", "0") == "1"
    stmt = (
        database.select(ApprovalMatrix)
        .filter_by(company_id=selected_company)
        .order_by(ApprovalMatrix.document_type, ApprovalMatrix.approval_level)
    )
    rules = database.session.execute(stmt).scalars().all()

    roles = database.session.execute(database.select(Roles).order_by(Roles.name)).scalars().all()
    users = database.session.execute(database.select(User).order_by(User.user)).scalars().all()

    from cacao_accounting.approval_engine import APPROVAL_SUBMIT_DOCTYPES
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    doc_types = [(k, v.label) for k, v in DOCUMENT_TYPES.items() if k in APPROVAL_SUBMIT_DOCTYPES]

    return render_template(
        "admin/approval_matrix.html",
        companies=companies,
        selected_company=selected_company,
        global_enabled=global_enabled,
        require_different_approver=require_different_approver,
        rules=rules,
        roles=roles,
        users=users,
        doc_types=doc_types,
        supported_doctypes=APPROVAL_SUBMIT_DOCTYPES,
        titulo=_("Matriz de Aprobaciones"),
    )


@admin.route("/me/pending-approvals", methods=["GET", "POST"])
@login_required
def pending_approvals():
    """Listado de documentos que requieren la aprobación del usuario actual."""
    from cacao_accounting.approval_engine import get_model_class

    if request.method == "POST":
        _process_pending_approval_post(ApprovalRequest, get_model_class)
        return redirect(url_for("admin.pending_approvals"))

    page = max(request.args.get("page", 1, type=int) or 1, 1)
    pagination = visible_pending_approval_items(page=page, per_page=20)

    return render_template(
        "admin/pending_approvals.html",
        pending_list=pagination.items,
        pagination=pagination,
        titulo=_("Mis Aprobaciones Pendientes"),
    )


def _handle_session_security_post():
    """Process a session-security action POST, returning a redirect or None."""
    action = request.form.get("action")
    if action == "toggle":
        new_state = request.form.get("enabled") == "on"
        if new_state and not smtp_is_configured():
            flash(_("Debe configurar el servidor SMTP antes de activar la protección de orígenes."), "danger")
            return redirect(url_for(SESSION_SECURITY_SETTINGS_ENDPOINT))
        set_session_security_enabled(new_state)
        database.session.commit()
        estado = _("activada") if new_state else _("desactivada")
        flash(_("Protección de orígenes {}.").format(estado), "success")
        return redirect(url_for(SESSION_SECURITY_SETTINGS_ENDPOINT))
    if action == "revoke":
        device_id = request.form.get("device_id")
        if device_id and revocar_dispositivo(device_id):
            database.session.commit()
            flash(_("Dispositivo revocado correctamente."), "success")
        return redirect(url_for(SESSION_SECURITY_SETTINGS_ENDPOINT))
    if action == "unlock":
        user_id = request.form.get("user_id")
        if user_id and desbloquear_cuenta_usuario(user_id):
            database.session.commit()
            flash(_("Cuenta desbloqueada correctamente."), "success")
        return redirect(url_for(SESSION_SECURITY_SETTINGS_ENDPOINT))
    return None


@admin.route("/settings/session-security", methods=["GET", "POST"])
@login_required
@modulo_activo("admin")
def session_security_settings():
    """Administra la configuración de seguridad de sesión y dispositivos reconocidos."""
    _require_system_admin()
    if is_desktop_mode():
        abort(403)

    if request.method == "POST":
        response = _handle_session_security_post()
        if response is not None:
            return response

    enabled = is_session_security_enabled()
    smtp_ok = smtp_is_configured()
    dispositivos = listar_todos_dispositivos()
    cuentas_bloqueadas = [
        (usuario, segundos, lockout_minutes_remaining(segundos)) for usuario, segundos in listar_cuentas_bloqueadas()
    ]

    return render_template(
        "admin/session_security.html",
        enabled=enabled,
        smtp_configured=smtp_ok,
        dispositivos=dispositivos,
        cuentas_bloqueadas=cuentas_bloqueadas,
        titulo=_("Seguridad de Sesión"),
    )
