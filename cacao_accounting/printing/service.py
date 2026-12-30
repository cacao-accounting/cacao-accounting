# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Central service for reusable document printing."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import cached_property
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit

from flask import abort, current_app, has_request_context, request
from werkzeug.exceptions import HTTPException
from jinja2 import BaseLoader, StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy import select

from cacao_accounting.database import Entity, database
from cacao_accounting.printing.exceptions import (
    PDFNotSupportedError,
    PrintPermissionError,
    PrintTemplateNotFoundError,
    PrintableDocumentNotRegisteredError,
    TemplateValidationError,
)
from cacao_accounting.printing.models import (
    PrintJobLog,
    PrintTemplate,
    PrintTemplateVersion,
    PublicDocumentValidation,
)
from cacao_accounting.printing.registry import PRINTABLE_DOCUMENTS, get_printable_document
from cacao_accounting.printing.settings import external_validation_base_url, external_validation_enabled
from cacao_accounting.printing.validation import ValidationService
from cacao_accounting.printing.validators import validate_css_safety, validate_template_security


from cacao_accounting.i18n import _

DOCUMENT_IS_NOT_AVAILABLE_FOR_THIS_COMPANY = "Document is not available for this company."


class _PrintPDFURLFetcher:
    """Fetch inline data and app-owned static files, never network resources."""

    # WeasyPrint 70 reads this flag when its URL wrapper handles fetch errors.
    # Errors stay non-fatal so rejected remote assets cannot break PDF output.
    _fail_on_errors = False

    def __init__(self, base_url: str, static_folder: str | None) -> None:
        from weasyprint.urls import URLFetcher, path2url

        self._data_fetcher = URLFetcher(allowed_protocols={"data"})
        self.base = urlsplit(base_url)
        self.static_root = Path(static_folder).resolve() if static_folder else None
        self.file_fetcher = URLFetcher(allowed_protocols={"file"})
        self._path2url = path2url

    def __call__(self, url: str) -> Any:
        """Resolve an approved resource or reject the request before I/O."""
        parts = urlsplit(url)
        if parts.scheme.lower() == "data":
            return self._data_fetcher(url)
        if not self._has_application_origin(parts):
            raise ValueError("PDF resource is outside the application static assets")

        static_path = self._static_path(parts.path)
        if static_path is None:
            raise ValueError("PDF resource is outside the application static assets")
        return self.file_fetcher(self._path2url(str(static_path)))

    def _has_application_origin(self, parts: SplitResult) -> bool:
        """Return whether a resource URL shares the request origin."""
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            return False
        return self._origin(parts) == self._origin(self.base)

    @staticmethod
    def _origin(parts: SplitResult) -> tuple[str, str, int]:
        """Normalize the default HTTP port when comparing origins."""
        scheme = parts.scheme.lower()
        try:
            port = parts.port
        except ValueError:
            return scheme, (parts.hostname or "").lower(), -1
        if port is None:
            port = 443 if scheme == "https" else 80
        return scheme, (parts.hostname or "").lower(), port

    def _static_path(self, url_path: str) -> Path | None:
        """Map only contained files beneath Flask's `/static/` directory."""
        static_prefix = "/static/"
        if self.static_root is None or not url_path.startswith(static_prefix):
            return None
        candidate = (self.static_root / unquote(url_path[len(static_prefix) :])).resolve()
        if not candidate.is_relative_to(self.static_root) or not candidate.is_file():
            return None
        return candidate


class PrintService:
    """Render registered documents with database-backed templates."""

    PAGE_SIZES = {"letter": "letter", "a4": "A4"}
    ORIENTATIONS = frozenset({"portrait", "landscape"})

    @cached_property
    def env(self) -> SandboxedEnvironment:
        """Create a sandboxed Jinja environment for print templates."""
        environment = SandboxedEnvironment(
            loader=BaseLoader(),
            autoescape=True,
            undefined=StrictUndefined,
        )
        environment.globals["_"] = _
        self._setup_filters(environment)
        return environment

    def render_preview_html(
        self,
        document_type: str,
        document_id: str | None,
        user: Any,
        company_code: str,
        template_id: str | int | None = None,
        sample: bool = False,
        return_url: str = "/",
        export_url: str = "/",
    ) -> str:
        """Render preview HTML for a sample or real document."""
        if not sample and get_printable_document(document_type) is not None:
            self._authorize_registered_print_attempt(document_type, user, company_code)
        template: PrintTemplate | None = None
        try:
            context = self._build_context(document_type, document_id, user, company_code, sample)
            template = self.resolve_template(
                document_type,
                company_code,
                template_id,
                allow_draft=sample,
                bank_account_id=self._template_bank_account_id(document_type, context),
            )
            rendered_body = self.env.from_string(template.template_body).render(**context)
            html = self.build_print_html(
                rendered_body,
                template.stylesheet_body,
                return_url=return_url,
                export_url=export_url,
                paper_size=getattr(template, "paper_size", "letter"),
                orientation=getattr(template, "orientation", "portrait"),
                is_fixed_size=getattr(template, "is_fixed_size", True),
            )
            self.log_print_job(
                company_code=company_code,
                user_id=self._user_id(user),
                document_type=document_type,
                document_id=document_id or "sample",
                template=template,
                output_format="html_preview",
            )
            return html
        except (
            PrintableDocumentNotRegisteredError,
            PrintPermissionError,
            PrintTemplateNotFoundError,
            TemplateValidationError,
            TemplateError,
            ValueError,
        ) as exc:
            self.log_print_job(
                company_code=company_code,
                user_id=self._user_id(user),
                document_type=document_type,
                document_id=document_id or "sample",
                template=template,
                output_format="html_preview",
                success=False,
                error_message=str(exc),
            )
            raise

    def render_pdf(
        self,
        document_type: str,
        document_id: str,
        user: Any,
        company_code: str,
        template_id: str | int | None = None,
    ) -> bytes:
        """Render a registered document as PDF bytes."""
        if get_printable_document(document_type) is not None:
            self._authorize_registered_print_attempt(document_type, user, company_code)
        template: PrintTemplate | None = None
        try:
            context = self._build_context(document_type, document_id, user, company_code, sample=False)
            template = self.resolve_template(
                document_type,
                company_code,
                template_id,
                bank_account_id=self._template_bank_account_id(document_type, context),
            )
            if not getattr(template, "is_fixed_size", True):
                raise PDFNotSupportedError(_("La plantilla seleccionada es de papel continuo y no admite exportación PDF."))
            rendered_body = self.env.from_string(template.template_body).render(**context)
            html_string = self.build_print_html(
                rendered_body,
                template.stylesheet_body,
                paper_size=getattr(template, "paper_size", "letter"),
                orientation=getattr(template, "orientation", "portrait"),
                is_fixed_size=getattr(template, "is_fixed_size", True),
            )
            pdf = self._render_pdf_document(html_string)
            self.log_print_job(
                company_code=company_code,
                user_id=self._user_id(user),
                document_type=document_type,
                document_id=document_id,
                template=template,
                output_format="pdf",
            )
            return bytes(pdf)
        except (
            PrintableDocumentNotRegisteredError,
            PrintPermissionError,
            PrintTemplateNotFoundError,
            TemplateValidationError,
            TemplateError,
            ValueError,
        ) as exc:
            self.log_print_job(
                company_code=company_code,
                user_id=self._user_id(user),
                document_type=document_type,
                document_id=document_id,
                template=template,
                output_format="pdf",
                success=False,
                error_message=str(exc),
            )
            raise

    def template_is_fixed_size(
        self,
        document_type: str,
        document_id: str,
        user: Any,
        company_code: str,
        template_id: str | int | None = None,
    ) -> bool:
        """Resuelve la plantilla efectiva para decidir si ofrece PDF."""
        context = self._build_context(document_type, document_id, user, company_code, sample=False)
        template = self.resolve_template(
            document_type,
            company_code,
            template_id,
            bank_account_id=self._template_bank_account_id(document_type, context),
        )
        return bool(getattr(template, "is_fixed_size", True))

    def validate_template(
        self,
        template_body: str,
        stylesheet_body: str | None,
        document_type: str,
        validate_pdf: bool = False,
        paper_size: str = "letter",
        orientation: str = "portrait",
        is_fixed_size: bool = True,
    ) -> bool:
        """Validate template safety, syntax and sample rendering."""
        validate_template_security(template_body)
        validate_css_safety(stylesheet_body)
        if is_fixed_size:
            try:
                self._normalize_page_settings(paper_size, orientation)
            except ValueError as exc:
                raise TemplateValidationError(str(exc)) from exc
        doc_def = get_printable_document(document_type)
        if doc_def is None:
            raise TemplateValidationError(
                _("Tipo de documento %(document_type)s no registrado.") % {"document_type": document_type}
            )

        try:
            context = doc_def["sample_context_builder"]()
            self._inject_validation_context(context, document_type, "sample", None)
            rendered = self.env.from_string(template_body).render(**context)
            validate_template_security(rendered)
            if not rendered.strip():
                raise TemplateValidationError(_("La plantilla renderizada esta vacia."))
            if "validation.qr_data_uri" in template_body:
                ValidationService().get_qr_data_uri("https://cacaocontent.com/public/validate_doc/sample")
            if validate_pdf and is_fixed_size:
                self._render_pdf_document(
                    self.build_print_html(
                        rendered,
                        stylesheet_body,
                        paper_size=paper_size,
                        orientation=orientation,
                        is_fixed_size=True,
                    )
                )
        except RuntimeError as exc:
            raise TemplateValidationError(str(exc)) from exc
        except TemplateError as exc:
            raise TemplateValidationError(_("Error de renderizado Jinja2: %(error)s") % {"error": exc}) from exc

        return True

    def create_version(self, template: PrintTemplate, change_note: str | None = None) -> None:
        """Store the current template body and CSS as a historical version."""
        database.session.add(
            PrintTemplateVersion(
                template_id=template.id,
                version=template.version,
                template_body=template.template_body,
                stylesheet_body=template.stylesheet_body,
                paper_size=template.paper_size,
                orientation=template.orientation,
                is_fixed_size=template.is_fixed_size,
                status=template.status,
                change_note=change_note,
            )
        )

    def resolve_template(
        self,
        document_type: str,
        company_code: str,
        template_id: str | int | None = None,
        allow_draft: bool = False,
        bank_account_id: str | None = None,
    ) -> PrintTemplate:
        """Resolve a published template by explicit id, bank-account default, company default or global default.

        Cuando ``bank_account_id`` esta definido (por ejemplo el cheque de una
        cuenta bancaria especifica) se prioriza el formato predeterminado para
        esa cuenta, permitiendo que cada institucion bancaria use su propio
        formato de cheque.
        """
        if get_printable_document(document_type) is None:
            raise PrintTemplateNotFoundError(
                _("Document type %(document_type)s is not registered.") % {"document_type": document_type}
            )
        if template_id:
            return self._resolve_template_by_id(
                document_type,
                company_code,
                template_id,
                allow_draft,
                bank_account_id,
            )

        resolved = self._resolve_published_default(document_type, company_code, bank_account_id)
        if resolved is not None:
            return resolved

        # A desktop database may have been created after the application
        # factory attempted to seed printing, while its tables did not yet
        # exist. Repair that state lazily on the first print request.
        from cacao_accounting.printing.seed import seed_print_templates

        seed_print_templates()
        resolved = self._resolve_published_default(document_type, company_code, bank_account_id)
        if resolved is not None:
            return resolved
        raise PrintTemplateNotFoundError(
            _("No published template found for %(document_type)s.") % {"document_type": document_type}
        )

    def _resolve_published_default(
        self,
        document_type: str,
        company_code: str,
        bank_account_id: str | None = None,
    ) -> PrintTemplate | None:
        """Resolve the published default template for a bank account, company or global scope."""
        if bank_account_id:
            bank_default = self._default_template(document_type, company_code, bank_account_id)
            if bank_default is not None:
                return bank_default
        company_default = self._default_template(document_type, company_code)
        if company_default is not None:
            return company_default
        return self._default_template(document_type, None)

    def _template_bank_account_id(self, document_type: str, context: dict[str, Any]) -> str | None:
        """Return the bank account that scopes template resolution for a document, if any."""
        if document_type != "check":
            return None
        check = context.get("check") or {}
        return str(check.get("bank_account_id") or "") or None

    @classmethod
    def _normalize_page_settings(cls, paper_size: str | None, orientation: str | None) -> tuple[str, str]:
        """Valida y normaliza el tamaño y la orientación configurados."""
        paper = str(paper_size or "letter").strip().lower()
        orient = str(orientation or "portrait").strip().lower()
        if paper not in cls.PAGE_SIZES:
            raise ValueError(_("Tamaño de papel no soportado: %(value)s.") % {"value": paper})
        if orient not in cls.ORIENTATIONS:
            raise ValueError(_("Orientación de papel no soportada: %(value)s.") % {"value": orient})
        return cls.PAGE_SIZES[paper], orient

    @classmethod
    def _page_rule_css(cls, paper_size: str | None, orientation: str | None) -> str:
        """Devuelve la regla `@page` que aplica la configuración seleccionada."""
        paper, orient = cls._normalize_page_settings(paper_size, orientation)
        return f"@page {{ size: {paper} {orient}; }}"

    def build_print_html(
        self,
        rendered_body: str,
        stylesheet_body: str | None,
        return_url: str = "/",
        export_url: str = "/",
        paper_size: str = "letter",
        orientation: str = "portrait",
        is_fixed_size: bool = True,
    ) -> str:
        """Build fixed-page PDF HTML or variable-height continuous-paper HTML."""
        validate_template_security(rendered_body)
        validate_css_safety(stylesheet_body)
        css = stylesheet_body or ""
        page_rule = self._page_rule_css(paper_size, orientation) if is_fixed_size else ""
        document_rule = (
            ".print-document { margin: 0 auto; max-width: 900px; }"
            if is_fixed_size
            else ".print-document { margin: 0; max-width: none; }"
        )
        safe_return_url = escape(return_url or "/", quote=True)
        safe_export_url = escape(export_url or "/", quote=True)
        export_link = (
            f'        <a href="{safe_export_url}" download="comprobante.pdf">Exportar PDF</a>\n' if is_fixed_size else ""
        )
        return (
            "<!doctype html>\n"
            '<html lang="es">\n'
            "<head>\n"
            '    <meta charset="utf-8">\n'
            "    <style>\n"
            "        .print-toolbar { display: flex; gap: 8px; margin: 0 auto 20px; max-width: 900px; }\n"
            "        .print-toolbar a, .print-toolbar button { border: 1px solid #6c757d; border-radius: 4px;\n"
            "            background: #fff; color: #212529; cursor: pointer; font: inherit; padding: 6px 12px;\n"
            "            text-decoration: none; }\n"
            "        .print-toolbar button { background: #0d6efd; border-color: #0d6efd; color: #fff; }\n"
            f"        {document_rule}\n"
            "        @media print {\n"
            "            [data-print-exclude] { display: none !important; }\n"
            "            .print-document { max-width: none; }\n"
            "        }\n"
            f"{css}\n"
            f"        {page_rule}\n"
            "    </style>\n"
            "</head>\n"
            "<body>\n"
            '    <nav class="print-toolbar" data-print-exclude="true" aria-label="Acciones de impresión">\n'
            f'        <a href="{safe_return_url}">Volver al comprobante</a>\n'
            '        <button type="button" onclick="window.print()">Imprimir</button>\n'
            f"{export_link}"
            "    </nav>\n"
            '    <main class="print-document">\n'
            f"{rendered_body}\n"
            "    </main>\n"
            "</body>\n"
            "</html>\n"
        )

    def log_print_job(
        self,
        *,
        company_code: str,
        user_id: str,
        document_type: str,
        document_id: str,
        template: PrintTemplate | None,
        output_format: str,
        success: bool = True,
        error_message: str | None = None,
    ) -> None:
        """Persist operational audit metadata for one print attempt."""
        database.session.add(
            PrintJobLog(
                company_code=company_code,
                user_id=user_id,
                document_type=document_type[:80],
                document_id=document_id[:26],
                template_id=template.id if template else None,
                template_version=template.version if template else None,
                output_format=output_format,
                success=success,
                error_message=error_message,
            )
        )
        database.session.commit()

    def _build_context(
        self,
        document_type: str,
        document_id: str | None,
        user: Any,
        company_code: str,
        sample: bool,
    ) -> dict[str, Any]:
        doc_def = get_printable_document(document_type)
        if doc_def is None:
            self._authorize_unknown_document_attempt(company_code)
            raise PrintableDocumentNotRegisteredError(
                _("Tipo de documento %(document_type)s no registrado.") % {"document_type": document_type}
            )
        if sample:
            context = doc_def["sample_context_builder"](user=user, company=company_code)
            self._inject_validation_context(context, document_type, "sample", company_code)
            return context
        if not document_id:
            raise ValueError(_("document_id is required for non-sample rendering."))
        self._authorize_document(document_type, document_id, user, company_code)
        context = doc_def["context_builder"](document_id, user, company_code)
        self._inject_audit_metadata(context, document_id, company_code)
        self._inject_validation_context(context, document_type, document_id, company_code)
        return context

    @staticmethod
    def _authorize_unknown_document_attempt(company_code: str) -> None:
        """Require access to a printable module before auditing an unknown type."""
        from cacao_accounting.decorators import exige_acceso_compania_cualquiera

        modules = tuple(sorted({definition["permission"].split(".", 1)[0] for definition in PRINTABLE_DOCUMENTS.values()}))
        exige_acceso_compania_cualquiera(modules, company_code)
        company_exists = database.session.execute(
            select(Entity.code).where(Entity.code == company_code, Entity.enabled.is_(True))
        ).scalar_one_or_none()
        if company_exists is None:
            abort(404)

    @staticmethod
    def _authorize_registered_print_attempt(document_type: str, user: Any, company_code: str) -> None:
        """Authorize the company before a denied attempt can be audited there."""
        from cacao_accounting.database import Entity
        from cacao_accounting.decorators import exige_acceso_compania

        company_exists = database.session.execute(
            select(Entity.code).where(Entity.code == company_code, Entity.enabled.is_(True))
        ).scalar_one_or_none()
        if company_exists is None:
            raise PrintPermissionError(_(DOCUMENT_IS_NOT_AVAILABLE_FOR_THIS_COMPANY))

        classification = str(getattr(user, "classification", "") or "").lower()
        if classification in {"customer", "supplier"}:
            if str(getattr(user, "company", "") or "") != str(company_code):
                raise PrintPermissionError(_(DOCUMENT_IS_NOT_AVAILABLE_FOR_THIS_COMPANY))
            return

        definition = get_printable_document(document_type)
        if definition is None:
            return
        module_name = definition["permission"].split(".", 1)[0]
        try:
            exige_acceso_compania(module_name, company_code, "consultar")
        except HTTPException as exc:
            raise PrintPermissionError(_("User has no permission to print this document.")) from exc

    def _inject_audit_metadata(self, context: dict[str, Any], document_id: str, company_code: str) -> None:
        """Add creation and approval actors from the immutable audit trail."""
        from cacao_accounting.database import AuditTrail

        events = (
            database.session.execute(
                select(AuditTrail)
                .filter_by(document_id=str(document_id), company=company_code)
                .order_by(AuditTrail.timestamp.asc(), AuditTrail.id.asc())
            )
            .scalars()
            .all()
        )
        audit = context.setdefault("audit", {})
        for event in events:
            actor = str(event.actor_name or event.actor_user_id or "Sistema")
            timestamp = event.timestamp.strftime("%Y-%m-%d %H:%M") if event.timestamp else None
            if event.action == "created" and not audit.get("created_at"):
                audit.update({"created_by": actor, "created_at": timestamp})
            elif event.action == "approved":
                audit.update({"approved_by": actor, "approved_at": timestamp})

    def _authorize_document(
        self,
        document_type: str,
        document_id: str,
        user: Any,
        company_code: str,
    ) -> None:
        """Ensure the user can print this exact document and company."""
        from cacao_accounting.database import (
            ComprobanteContable,
            DeliveryNote,
            ExchangeRevaluation,
            ImportLandedCost,
            PaymentEntry,
            PurchaseInvoice,
            PurchaseOrder,
            PurchaseQuotation,
            PurchaseReceipt,
            PurchaseRequest,
            SalesInvoice,
            SalesOrder,
            SalesQuotation,
            SalesRequest,
            StockEntry,
            SupplierQuotation,
            WithholdingCertificate,
        )

        models = {
            "journal_entry": ComprobanteContable,
            "sales_invoice": SalesInvoice,
            "sales_credit_note": SalesInvoice,
            "sales_debit_note": SalesInvoice,
            "sales_return": SalesInvoice,
            "purchase_invoice": PurchaseInvoice,
            "purchase_credit_note": PurchaseInvoice,
            "purchase_debit_note": PurchaseInvoice,
            "purchase_order": PurchaseOrder,
            "sales_order": SalesOrder,
            "sales_request": SalesRequest,
            "purchase_request": PurchaseRequest,
            "supplier_quotation": SupplierQuotation,
            "request_for_quotation": PurchaseQuotation,
            "purchase_receipt": PurchaseReceipt,
            "landed_cost": ImportLandedCost,
            "delivery_note": DeliveryNote,
            "stock_entry": StockEntry,
            "quotation": SalesQuotation,
            "sales_quotation": SalesQuotation,
            "payment_entry": PaymentEntry,
            "check": PaymentEntry,
            "bank_transfer": PaymentEntry,
            "cash_receipt": PaymentEntry,
            "exchange_revaluation": ExchangeRevaluation,
            "withholding_certificate": WithholdingCertificate,
        }
        model = models.get(document_type)
        if model is None:
            raise PrintPermissionError(_("Document type has no authorization policy."))
        document = database.session.get(model, document_id)
        if document is None:
            raise PrintPermissionError(_("Document not found."))
        if document_type == "check" and str(getattr(document, "mode_of_payment", "") or "").lower() != "check":
            raise PrintPermissionError(_("Solo se puede imprimir cheque en pagos con forma de pago cheque."))
        document_company = getattr(document, "company", None) or getattr(document, "entity", None)
        if str(document_company or "") != str(company_code):
            raise PrintPermissionError(_(DOCUMENT_IS_NOT_AVAILABLE_FOR_THIS_COMPANY))

        classification = str(getattr(user, "classification", "") or "").lower()
        if classification in {"customer", "supplier"}:
            self._authorize_portal_document(document, document_type, user, company_code, classification)

    def _authorize_portal_document(
        self,
        document: Any,
        document_type: str,
        user: Any,
        company_code: str,
        classification: str,
    ) -> None:
        """Autorization for portal users (customer/supplier)."""
        del document_type
        # #1562: el portal navega únicamente la compañía propia del
        # usuario; que el tercero esté compartido con otra compañía no
        # concede la impresión de esa otra compañía.
        user_company = str(getattr(user, "company", "") or "")
        if not user_company or user_company != str(company_code):
            raise PrintPermissionError(_(DOCUMENT_IS_NOT_AVAILABLE_FOR_THIS_COMPANY))
        party_id = getattr(user, "party_id", None)
        party_column = {"customer": "customer_id", "supplier": "supplier_id"}.get(classification, "customer_id")
        if not party_id or getattr(document, party_column, None) != party_id:
            verb = "customer" if classification == "customer" else "supplier"
            raise PrintPermissionError(_("Document is not available for this %(verb)s.") % {"verb": verb})
        self._require_active_portal_party(party_id, user_company)

    def _require_active_portal_party(self, party_id: str, company_code: str) -> None:
        """Exige tercero y vínculo activos para imprimir desde el portal (#1919)."""
        from cacao_accounting.database import CompanyParty, Party

        party = database.session.get(Party, party_id)
        if party is None or not party.is_active:
            raise PrintPermissionError(_("El documento no está disponible para este tercero."))
        link = database.session.execute(
            select(CompanyParty.id).where(
                CompanyParty.company == str(company_code),
                CompanyParty.party_id == party_id,
                CompanyParty.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if link is None:
            raise PrintPermissionError(_("El documento no está disponible para este tercero."))

    def _resolve_template_by_id(
        self,
        document_type: str,
        company_code: str,
        template_id: str | int,
        allow_draft: bool,
        bank_account_id: str | None = None,
    ) -> PrintTemplate:
        template = database.session.get(PrintTemplate, template_id)
        if template is None or template.document_type != document_type:
            raise PrintTemplateNotFoundError(_("Template not found for requested document type."))
        if template.company_code not in (None, company_code):
            raise PrintPermissionError(_("Template is not available for this company."))
        if template.bank_account_id is not None and template.bank_account_id != bank_account_id:
            raise PrintTemplateNotFoundError(_("Template not found for requested document type."))
        if template.status != "published" and not allow_draft:
            raise PrintTemplateNotFoundError(_("Template is not published."))
        return template

    def _default_template(
        self,
        document_type: str,
        company_code: str | None,
        bank_account_id: str | None = None,
    ) -> PrintTemplate | None:
        query = select(PrintTemplate).filter_by(
            company_code=company_code,
            document_type=document_type,
            status="published",
            is_default=True,
        )
        if bank_account_id:
            query = query.filter(PrintTemplate.bank_account_id == bank_account_id)
        else:
            query = query.filter(PrintTemplate.bank_account_id.is_(None))
        return database.session.execute(query.order_by(PrintTemplate.id)).scalars().first()

    def _inject_validation_context(
        self,
        context: dict[str, Any],
        document_type: str,
        document_id: str | None,
        company_code: str | None,
    ) -> None:
        if not external_validation_enabled() or not document_id or document_id == "sample":
            context["validation"] = self._empty_validation_context()
            return

        query = select(PublicDocumentValidation).filter_by(document_type=document_type, document_id=str(document_id))
        if company_code:
            query = query.filter_by(company_code=company_code)
        val_record = database.session.execute(query).scalars().first()
        if val_record is None or not val_record.is_enabled:
            context["validation"] = self._empty_validation_context()
            return

        public_url = f"{external_validation_base_url()}/public/validate_doc/{val_record.public_token}"
        context["validation"] = {
            "enabled": True,
            "public_url": public_url,
            "qr_data_uri": ValidationService().get_qr_data_uri(public_url),
            "token": val_record.public_token,
        }

    def _setup_filters(self, environment: SandboxedEnvironment) -> None:
        from cacao_accounting import format_money_with_currency, format_quantity
        from flask_babel import format_date, format_datetime

        def instant(value: Any, formatter: Any) -> Any:
            """Formatea instantes reales; el sello de auditoría ya llega como texto (#2131)."""
            if isinstance(value, (datetime, date)):
                return formatter(value)
            return value

        def percent_filter(value: Any) -> str:
            try:
                return f"{Decimal(str(value or 0)).quantize(Decimal('0.01'))}%"
            except (InvalidOperation, ValueError, TypeError):
                return "0.00%"

        def default_text_filter(value: Any, default: str = "-") -> Any:
            return value if value not in (None, "") else default

        def status_label(value: Any) -> str:
            labels = {
                "draft": _("BORRADOR"),
                "borrador": _("BORRADOR"),
                "posted": _("CONTABILIZADO"),
                "submitted": _("APROBADO"),
                "approved": _("APROBADO"),
                "void": _("ANULADO"),
                "cancelled": _("ANULADO"),
                "anulado": _("ANULADO"),
                "reverted": _("REVERTIDO"),
                "rejected": _("RECHAZADO"),
                "closed": _("CERRADO"),
            }
            return labels.get(str(value).lower(), _("Estado desconocido"))

        environment.filters.update(
            {
                "money": format_money_with_currency,
                "number": format_quantity,
                "date": lambda value: instant(value, format_date),
                "datetime": lambda value: instant(value, format_datetime),
                "percent": percent_filter,
                "default_text": default_text_filter,
                "status_label": status_label,
            }
        )

    def _base_url(self) -> str:
        if has_request_context():
            return request.url_root
        return current_app.config.get("SERVER_NAME") or "http://localhost/"

    def _render_pdf_document(self, html_string: str) -> bytes:
        """Render a PDF without allowing WeasyPrint to make network requests."""
        try:
            from weasyprint import HTML
        except (ImportError, OSError) as exc:
            raise TemplateValidationError(
                _("La generación de PDF no está disponible en este entorno; verifique WeasyPrint y sus dependencias.")
            ) from exc

        base_url = self._base_url()
        fetcher = _PrintPDFURLFetcher(base_url, current_app.static_folder)
        return bytes(HTML(string=html_string, base_url=base_url, url_fetcher=fetcher).write_pdf())

    def _empty_validation_context(self) -> dict[str, str | bool | None]:
        return {"enabled": False, "public_url": None, "qr_data_uri": None, "token": None}

    def _user_id(self, user: Any) -> str:
        return str(getattr(user, "id", None) or getattr(user, "user", None) or user)
