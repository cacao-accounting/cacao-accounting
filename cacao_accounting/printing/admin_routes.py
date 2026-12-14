# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Administrative routes for print templates."""

from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from cacao_accounting.database import Bank, BankAccount, Entity, Roles, RolesUser, database
from cacao_accounting.decorators import resolve_required_company, _single_authorized_company
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.printing.exceptions import PrintableDocumentNotRegisteredError, PrintingError, TemplateValidationError
from cacao_accounting.printing.models import PrintTemplate, PrintTemplateVersion
from cacao_accounting.printing.registry import get_printable_document, list_printable_documents
from cacao_accounting.printing.service import PrintService
from cacao_accounting.printing.settings import (
    DEFAULT_VALIDATION_BASE_URL,
    external_validation_base_url,
    external_validation_enabled,
    save_external_validation_settings,
)

from cacao_accounting.i18n import _

printing_admin = Blueprint("printing_admin", __name__, template_folder="templates")

_ENDPOINT_LIST_TEMPLATES = "printing_admin.list_templates"


@printing_admin.route("/admin/print-templates")
@login_required
def list_templates():
    """List print templates for administrators."""
    _require_print_admin()
    templates = (
        database.session.execute(select(PrintTemplate).order_by(PrintTemplate.document_type, PrintTemplate.code))
        .scalars()
        .all()
    )
    alcance = _companias_de_plantillas_visibles()
    if alcance is not None:
        # En Cloud el listado solo expone plantillas globales y de compañías
        # concedidas; los metadatos de otros tenants no son visibles.
        templates = [t for t in templates if not t.company_code or t.company_code in alcance]
    bank_labels = {account["id"]: account["label"] for account in _bank_account_options()}
    return render_template(
        "admin/print_template_list.html",
        templates=templates,
        bank_labels=bank_labels,
        document_labels=dict(list_printable_documents()),
    )


@printing_admin.route("/admin/print-templates/settings", methods=["GET", "POST"])
@login_required
def validation_settings():
    """Manage global settings for public document validation."""
    _require_print_admin()
    if request.method == "POST":
        enabled = request.form.get("external_document_validation_enabled") == "on"
        base_url = request.form.get("external_document_validation_base_url")
        try:
            save_external_validation_settings(enabled, base_url)
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template(
                "admin/print_validation_settings.html",
                validation_enabled=enabled,
                validation_base_url=(base_url or "").strip(),
                default_validation_base_url=DEFAULT_VALIDATION_BASE_URL,
            )
        flash(_("Configuración de validación externa actualizada."), "success")
        return redirect(url_for("printing_admin.validation_settings"))

    return render_template(
        "admin/print_validation_settings.html",
        validation_enabled=external_validation_enabled(),
        validation_base_url=external_validation_base_url(),
        default_validation_base_url=DEFAULT_VALIDATION_BASE_URL,
    )


@printing_admin.route("/admin/print-templates/new", methods=["GET", "POST"])
@login_required
def create_template():
    """Create a draft print template."""
    _require_print_admin()
    if request.method == "POST":
        try:
            document_type = request.form.get("document_type") or ""
            template_body = request.form.get("template_body") or ""
            stylesheet_body = request.form.get("stylesheet_body")
            company_code = request.form.get("company_code") or None
            _exige_alcance_compania_plantilla(company_code)
            PrintService().validate_template(
                template_body,
                stylesheet_body,
                document_type,
                paper_size=request.form.get("paper_size") or "letter",
                orientation=request.form.get("orientation") or "portrait",
                is_fixed_size=_form_is_fixed_size(),
            )
            template = PrintTemplate(
                company_code=company_code,
                document_type=document_type,
                bank_account_id=_form_bank_account_id(company_code=company_code),
                code=request.form.get("code") or "",
                name=request.form.get("name") or "",
                description=request.form.get("description"),
                template_body=template_body,
                stylesheet_body=stylesheet_body,
                paper_size=request.form.get("paper_size") or "letter",
                orientation=request.form.get("orientation") or "portrait",
                is_fixed_size=_form_is_fixed_size(),
                status="draft",
                created_by=_current_user_id(),
            )
            database.session.add(template)
            database.session.commit()
        except TemplateValidationError as exc:
            database.session.rollback()
            flash(_("Error al crear plantilla: %(error)s") % {"error": exc}, "danger")
            return _render_form(None)
        except IntegrityError:
            # Un código repetido en la misma compañía y tipo documental es un
            # conflicto de dominio, no un 500 (#1929).
            database.session.rollback()
            flash(_("Ya existe una plantilla con ese código para el tipo documental."), "danger")
            return _render_form(None)
        flash(_("Plantilla creada exitosamente."), "success")
        return redirect(url_for("printing_admin.edit_template", template_id=template.id))
    return _render_form(None)


@printing_admin.route("/admin/print-templates/<int:template_id>/edit", methods=["GET", "POST"])
@login_required
def edit_template(template_id: int):
    """Edit a non-system print template."""
    _require_print_admin()
    template = _get_template(template_id)
    _exige_alcance_compania_plantilla(template.company_code)
    if template.is_system:
        flash(_("Las plantillas de sistema no pueden editarse directamente."), "warning")
        return redirect(url_for(_ENDPOINT_LIST_TEMPLATES))
    if request.method == "POST":
        _update_template_from_form(template)
    return _render_form(template)


@printing_admin.route("/admin/print-templates/<int:template_id>/duplicate", methods=["POST"])
@login_required
def duplicate_template(template_id: int):
    """Duplicate a template as editable draft."""
    _require_print_admin()
    source = _get_template(template_id)
    _exige_alcance_compania_plantilla(source.company_code)
    try:
        PrintService().validate_template(
            source.template_body,
            source.stylesheet_body,
            source.document_type,
            paper_size=source.paper_size,
            orientation=source.orientation,
            is_fixed_size=source.is_fixed_size,
        )
        copy = PrintTemplate(
            company_code=source.company_code,
            document_type=source.document_type,
            bank_account_id=source.bank_account_id,
            code=_copy_code(source.code, source.company_code, source.document_type),
            name=f"{_('Copia de')} {source.name}",
            description=source.description,
            template_body=source.template_body,
            stylesheet_body=source.stylesheet_body,
            paper_size=source.paper_size,
            orientation=source.orientation,
            is_fixed_size=source.is_fixed_size,
            status="draft",
            is_system=False,
            is_default=False,
            created_by=_current_user_id(),
        )
        database.session.add(copy)
        database.session.commit()
    except TemplateValidationError as exc:
        database.session.rollback()
        flash(_("No se pudo duplicar la plantilla: %(error)s") % {"error": exc}, "danger")
        return redirect(url_for(_ENDPOINT_LIST_TEMPLATES))
    except IntegrityError:
        database.session.rollback()
        flash(_("No se pudo duplicar la plantilla porque el código ya existe."), "danger")
        return redirect(url_for(_ENDPOINT_LIST_TEMPLATES))
    flash(_("Plantilla duplicada exitosamente."), "success")
    return redirect(url_for("printing_admin.edit_template", template_id=copy.id))


@printing_admin.route("/admin/print-templates/<int:template_id>/publish", methods=["POST"])
@login_required
def publish_template(template_id: int):
    """Validate and publish a print template."""
    _require_print_admin()
    template = _get_template(template_id)
    _exige_alcance_compania_plantilla(template.company_code)
    try:
        PrintService().validate_template(
            template.template_body,
            template.stylesheet_body,
            template.document_type,
            validate_pdf=template.is_fixed_size and not is_desktop_mode(),
            paper_size=template.paper_size,
            orientation=template.orientation,
            is_fixed_size=template.is_fixed_size,
        )
        template.status = "published"
        template.updated_by = _current_user_id()
        database.session.commit()
        flash(_("Plantilla publicada."), "success")
    except (TemplateValidationError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash(_("Error al publicar: %(error)s") % {"error": exc}, "danger")
    return redirect(url_for(_ENDPOINT_LIST_TEMPLATES))


@printing_admin.route("/admin/print-templates/<int:template_id>/archive", methods=["POST"])
@login_required
def archive_template(template_id: int):
    """Archive a non-system print template."""
    _require_print_admin()
    template = _get_template(template_id)
    _exige_alcance_compania_plantilla(template.company_code)
    if template.is_system:
        flash(_("Las plantillas de sistema no pueden archivarse."), "warning")
    else:
        template.status = "archived"
        template.is_default = False
        template.updated_by = _current_user_id()
        database.session.commit()
        flash(_("Plantilla archivada."), "success")
    return redirect(url_for(_ENDPOINT_LIST_TEMPLATES))


@printing_admin.route("/admin/print-templates/<int:template_id>/set-default", methods=["POST"])
@login_required
def set_default_template(template_id: int):
    """Set one published template as default for its company and document type."""
    _require_print_admin()
    template = _get_template(template_id)
    _exige_alcance_compania_plantilla(template.company_code)
    if template.status != "published":
        flash(_("Solo las plantillas publicadas pueden ser predeterminadas."), "warning")
        return redirect(url_for(_ENDPOINT_LIST_TEMPLATES))
    _clear_default(template)
    template.is_default = True
    template.updated_by = _current_user_id()
    database.session.commit()
    flash(_("Plantilla marcada como predeterminada."), "success")
    return redirect(url_for(_ENDPOINT_LIST_TEMPLATES))


@printing_admin.route("/admin/print-templates/<int:template_id>/preview")
@login_required
def preview_template(template_id: int):
    """Preview a template with sample data inside an iframe."""
    _require_print_admin()
    template = _get_template(template_id)
    _exige_alcance_compania_plantilla(template.company_code)
    company = request.args.get("company")
    if template.company_code:
        company_code = resolve_required_company(template.company_code, "accounting")
    elif company:
        _exige_alcance_compania_plantilla(company)
        company_code = company
    else:
        company_code = _single_authorized_company("accounting") or abort(400, description=_("La compañía es obligatoria."))
    try:
        return PrintService().render_preview_html(
            document_type=template.document_type,
            document_id=None,
            user=current_user,
            company_code=company_code,
            template_id=template.id,
            sample=True,
        )
    except PrintableDocumentNotRegisteredError:
        abort(404)
    except PrintingError as exc:
        return _("Error al generar la vista previa: %(error)s") % {"error": exc}, 500


@printing_admin.route("/admin/print-templates/<int:template_id>/versions")
@login_required
def template_versions(template_id: int):
    """Show template version history."""
    _require_print_admin()
    template = _get_template(template_id)
    _exige_alcance_compania_plantilla(template.company_code)
    versions = (
        database.session.execute(
            select(PrintTemplateVersion).filter_by(template_id=template.id).order_by(PrintTemplateVersion.version.desc())
        )
        .scalars()
        .all()
    )
    return render_template(
        "admin/print_template_list.html",
        templates=[template],
        versions=versions,
        bank_labels={account["id"]: account["label"] for account in _bank_account_options()},
        document_labels=dict(list_printable_documents()),
    )


def _update_template_from_form(template: PrintTemplate) -> None:
    service = PrintService()
    try:
        body = request.form.get("template_body") or ""
        css = request.form.get("stylesheet_body")
        service.validate_template(
            body,
            css,
            template.document_type,
            paper_size=request.form.get("paper_size") or "letter",
            orientation=request.form.get("orientation") or "portrait",
            is_fixed_size=_form_is_fixed_size(),
        )
        service.create_version(template, change_note=request.form.get("change_note"))
        template.name = request.form.get("name") or template.name
        template.description = request.form.get("description")
        template.bank_account_id = _form_bank_account_id(company_code=template.company_code)
        template.template_body = body
        template.stylesheet_body = css
        template.paper_size = request.form.get("paper_size") or "letter"
        template.orientation = request.form.get("orientation") or "portrait"
        template.is_fixed_size = _form_is_fixed_size()
        template.version += 1
        template.updated_by = _current_user_id()
        database.session.commit()
        flash(_("Plantilla actualizada exitosamente."), "success")
    except (TemplateValidationError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash(_("Error al actualizar plantilla: %(error)s") % {"error": exc}, "danger")


def _render_form(template: PrintTemplate | None):
    doc_types = list_printable_documents()
    companies = database.session.execute(select(Entity).filter_by(enabled=True)).scalars().all()
    alcance = _companias_de_plantillas_visibles()
    if alcance is not None:
        # En Cloud solo se ofrecen compañías con concesión explícita; una
        # plantilla global (sin compañía) sigue disponible como opción vacía.
        companies = [c for c in companies if c.code in alcance]
    bank_accounts = _bank_account_options()
    definition = get_printable_document(template.document_type) if template else None
    return render_template(
        "admin/print_template_form.html",
        doc_types=doc_types,
        companies=companies,
        bank_accounts=bank_accounts,
        template=template,
        schema=definition["schema"] if definition else {},
        snippets=definition["snippets"] if definition else [],
    )


def _bank_account_options() -> list[dict[str, str]]:
    """List bank accounts (with their bank) available to scope check formats."""
    rows = database.session.execute(
        select(BankAccount, Bank.name)
        .join(Bank, Bank.id == BankAccount.bank_id)
        .order_by(BankAccount.company, Bank.name, BankAccount.account_name)
    ).all()
    alcance = _companias_de_plantillas_visibles()
    return [
        {
            "id": account.id,
            "company": account.company,
            "label": f"{bank_name} - {account.account_name} ({account.account_no or ''})",
        }
        for account, bank_name in rows
        if alcance is None or not account.company or account.company in alcance
    ]


def _form_is_fixed_size() -> bool:
    """Preserva el formato fijo cuando el formulario legacy no envía el campo."""
    values = request.form.getlist("is_fixed_size")
    return True if not values else "1" in values


def _form_bank_account_id(company_code: str | None = None) -> str | None:
    """Return the bank account selected in the form validating its company scope.

    ``company_code`` permite validar contra la compania efectiva de la
    plantilla cuando el formulario no reenvia el campo (por ejemplo al editar).
    """
    bank_account_id = request.form.get("bank_account_id") or None
    if not bank_account_id:
        return None
    account = database.session.get(BankAccount, bank_account_id)
    if account is None:
        raise TemplateValidationError(_("La cuenta bancaria seleccionada no existe."))
    effective_company = company_code or request.form.get("company_code") or None
    if effective_company and account.company != effective_company:
        raise TemplateValidationError(_("La cuenta bancaria no pertenece a la compañía indicada."))
    return bank_account_id


def _get_template(template_id: int) -> PrintTemplate:
    template = database.session.get(PrintTemplate, template_id)
    if template is None:
        abort(404)
    return template


def _exige_alcance_compania_plantilla(company_code: str | None) -> None:
    """Exige concesión explícita de compañía sobre plantillas en Cloud.

    #1828/#2198: la clasificación o el rol de administración no conceden
    compañías implícitas en Cloud; el acceso a la configuración de una
    compañía debe estar en ``UserCompanyAccess``. Las plantillas globales
    (``company_code=None``) son artefactos de configuración del sistema y
    conservan la única puerta del administrador de impresión.
    """
    if is_desktop_mode():
        return
    if not company_code:
        return
    from cacao_accounting.company_context import explicit_company_grants

    if company_code not in explicit_company_grants():
        abort(403)


def _companias_de_plantillas_visibles() -> set[str] | None:
    """Alcance de compañías para listar plantillas en Cloud (``None`` = todas)."""
    if is_desktop_mode():
        return None
    from cacao_accounting.company_context import explicit_company_grants

    return explicit_company_grants()


def _clear_default(template: PrintTemplate) -> None:
    """Clear the default flag for the template scope (company, document and bank account)."""
    bank_filter = (
        PrintTemplate.bank_account_id.is_(None)
        if template.bank_account_id is None
        else (PrintTemplate.bank_account_id == template.bank_account_id)
    )
    database.session.execute(
        database.update(PrintTemplate)
        .where(
            PrintTemplate.company_code == template.company_code,
            PrintTemplate.document_type == template.document_type,
            bank_filter,
        )
        .values(is_default=False)
    )


def _copy_code(code: str, company_code: str | None, document_type: str | None) -> str:
    """Genera un código de copia único dentro de compañía y tipo documental."""
    base = f"{code}_copy"
    candidate = base
    suffix = 2
    while database.session.execute(
        select(PrintTemplate.id).filter_by(
            company_code=company_code,
            document_type=document_type,
            code=candidate,
        )
    ).first():
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _current_user_id() -> str:
    return str(getattr(current_user, "id", ""))


def _require_print_admin() -> None:
    if not _is_print_admin():
        abort(403)


def _is_print_admin() -> bool:
    """Indica si el usuario actual administra el sistema.

    Aplica la misma política general de ``admin.services.is_system_admin_user``:
    clasificación ``admin`` o rol ``admin`` vigente, siempre con el usuario
    activo. Antes solo el rol contaba y un administrador por clasificación
    recibía 403 en impresión pese a administrar el resto del sistema.
    """
    if not current_user or not getattr(current_user, "is_authenticated", False):
        return False
    if getattr(current_user, "active", None) is not True:
        return False
    if getattr(current_user, "classification", None) == "admin":
        return True
    user_id = _current_user_id()
    admin_role = database.session.execute(select(Roles).filter_by(name="admin")).scalars().first()
    if admin_role is None:
        return False
    return (
        database.session.execute(
            select(RolesUser).filter_by(user_id=user_id, role_id=admin_role.id).where(RolesUser.active.is_(True))
        )
        .scalars()
        .first()
        is not None
    )
