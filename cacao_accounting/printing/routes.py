# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Public validation and operational print routes."""

from __future__ import annotations

from urllib.parse import urlsplit

from flask import Blueprint, Response, abort, current_app, render_template, request, url_for
from flask_login import current_user, login_required

from cacao_accounting.printing.exceptions import PDFNotSupportedError, PrintingError
from cacao_accounting.logs import log
from cacao_accounting.printing.service import PrintService
from cacao_accounting.printing.settings import external_validation_enabled
from cacao_accounting.printing.validation import ValidationService
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.limiter import limiter

from cacao_accounting.i18n import _

CACAO_APP_PAGINA_INICIO = "cacao_app.pagina_inicio"

printing_public = Blueprint("printing_public", __name__)


@printing_public.route("/public/validate_doc/<token>")
@limiter.limit("60 per minute")
def validate_document(token: str):
    """Validate a public document token without authentication."""
    if not external_validation_enabled():
        return _("Validación no disponible"), 403

    service = ValidationService()
    result = service.validate_token(token)
    if result["status"] == "unavailable":
        return _("Documento no encontrado o validación no disponible"), 404

    view = service.build_public_view(result)
    if view is None:
        return _("Documento no encontrado o validación no disponible"), 404
    return render_template("public/validation_result.html", validation=view)


@printing_public.route("/print/<document_type>/<document_id>/preview")
@login_required
def preview_document(document_type: str, document_id: str) -> str:
    """Render an operational document preview."""
    company = request.args.get("company") or _current_company()
    template_id = request.args.get("template_id")
    return_url = _safe_return_url(request.args.get("return_url"))
    export_url = url_for(
        "printing_public.document_pdf",
        document_type=document_type,
        document_id=document_id,
        company=company,
        template_id=template_id,
    )
    try:
        return PrintService().render_preview_html(
            document_type=document_type,
            document_id=document_id,
            user=current_user,
            company_code=company,
            template_id=template_id,
            return_url=return_url,
            export_url=export_url,
        )
    except PrintingError:
        log.exception(
            "Error generando vista previa de impresión: type={} id={} company={}",
            document_type,
            document_id,
            company,
        )
        abort(404)


@printing_public.route("/print/<document_type>/<document_id>/pdf")
@login_required
def document_pdf(document_type: str, document_id: str) -> Response:
    """Render an operational document as PDF."""
    company = request.args.get("company") or _current_company()
    template_id = request.args.get("template_id")
    try:
        pdf = PrintService().render_pdf(
            document_type=document_type,
            document_id=document_id,
            user=current_user,
            company_code=company,
            template_id=template_id,
        )
    except PDFNotSupportedError as exc:
        log.warning("PDF no disponible para plantilla continua: {}", exc)
        abort(409)
    except PrintingError:
        log.exception(
            "Error generando PDF de impresión: type={} id={} company={}",
            document_type,
            document_id,
            company,
        )
        abort(404)
    return Response(pdf, mimetype="application/pdf")


def _current_company() -> str:
    from cacao_accounting.database import Entity, database

    if not is_desktop_mode():
        user_company = getattr(current_user, "company", None)
        if user_company:
            return str(user_company)

        default_entity = database.session.execute(database.select(Entity).filter_by(status="default")).scalars().first()
        if default_entity is not None:
            return str(default_entity.code)

    first_entity = (
        database.session.execute(database.select(Entity).order_by(Entity.created.asc(), Entity.code.asc())).scalars().first()
    )
    if first_entity is not None:
        return str(first_entity.code)

    configured_company = current_app.config.get("DEFAULT_COMPANY")
    return str(configured_company) if configured_company else ""


def _safe_return_url(value: str | None) -> str:
    """Return an internal destination for the preview's back button."""
    if not value:
        return url_for(CACAO_APP_PAGINA_INICIO)
    if not value.startswith("/") or value.startswith("//"):
        return url_for(CACAO_APP_PAGINA_INICIO)
    if "\\" in value or "%5c" in value.lower():
        return url_for(CACAO_APP_PAGINA_INICIO)
    if any(ord(character) < 32 for character in value):
        return url_for(CACAO_APP_PAGINA_INICIO)
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return url_for(CACAO_APP_PAGINA_INICIO)
    return value
