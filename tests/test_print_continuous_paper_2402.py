# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2402: plantillas continuas globales sin PDF ni tamaño de página fijo."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from flask_babel import force_locale
from sqlalchemy import select

from cacao_accounting.database import SalesRequest, database
from cacao_accounting.printing.exceptions import PDFNotSupportedError, TemplateValidationError
from cacao_accounting.printing.models import PrintJobLog, PrintTemplate, PrintTemplateVersion
from cacao_accounting.printing.service import PrintService


def _template_body() -> str:
    """Cuerpo continuo válido para cualquier contexto registrado."""
    return "<p>Documento continuo</p>"


def test_modelo_y_version_conservan_el_modo_continuo(entorno_contable_aislado):
    """El valor predeterminado es fijo y el snapshot guarda el modo seleccionado."""
    app = entorno_contable_aislado.app
    with app.app_context():
        template = PrintTemplate(
            document_type="sales_invoice",
            code=f"CONT-{uuid4().hex[:8]}",
            name="Continua",
            template_body=_template_body(),
        )
        database.session.add(template)
        database.session.flush()
        assert template.is_fixed_size is True
        template.is_fixed_size = False
        PrintService().create_version(template, change_note="Cambio a continuo")
        database.session.flush()
        version = database.session.execute(
            select(PrintTemplateVersion).filter_by(template_id=template.id).order_by(PrintTemplateVersion.id.desc())
        ).scalar_one()
        assert version.is_fixed_size is False


def test_html_continuo_no_impone_pagina_ni_pdf():
    """El HTML conserva el CSS de 58 mm y ofrece solo impresión del navegador."""
    html = PrintService().build_print_html(
        "<div class='ticket'>Linea 1\nLinea 2\nTotal 100</div>",
        "@page { margin: 0; } .ticket { width: 58mm; }",
        is_fixed_size=False,
    )

    assert "width: 58mm" in html
    assert "Linea 1" in html and "Linea 2" in html and "Total 100" in html
    assert "size: letter" not in html and "size: A4" not in html
    assert "Exportar PDF" not in html
    assert "window.print()" in html
    assert "data-print-exclude" in html and "@media print" in html


def test_validacion_continua_no_exige_pdf_ni_tamano_valido(monkeypatch):
    """Una plantilla continua se valida como Jinja/HTML sin invocar WeasyPrint."""
    service = PrintService()
    invocado = False

    def fallar(_html):
        nonlocal invocado
        invocado = True
        raise AssertionError("No debe generar PDF")

    monkeypatch.setattr(service, "_render_pdf_document", fallar)

    assert service.validate_template(
        _template_body(),
        ".ticket { width: 80mm; }",
        "sales_invoice",
        validate_pdf=True,
        paper_size="b5",
        orientation="diagonal",
        is_fixed_size=False,
    )
    assert invocado is False


@pytest.mark.parametrize("document_type", ["sales_invoice", "journal_entry"])
def test_validacion_continua_es_global_por_doctype(document_type):
    """El mismo contrato continuo funciona en ventas y contabilidad."""
    assert PrintService().validate_template(
        _template_body(),
        ".ticket { width: 58mm; }",
        document_type,
        is_fixed_size=False,
    )


def test_validacion_fija_sigue_rechazando_configuracion_invalida():
    """La rama fija conserva el contrato previo de tamaño/orientación."""
    with pytest.raises(TemplateValidationError, match="no soportad"):
        PrintService().validate_template(_template_body(), "", "sales_invoice", paper_size="b5")


def test_render_pdf_rechaza_plantilla_continua(monkeypatch):
    """El servicio no convierte silenciosamente una plantilla continua en carta."""
    service = PrintService()
    monkeypatch.setattr(service, "_build_context", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        service,
        "resolve_template",
        lambda *args, **kwargs: SimpleNamespace(is_fixed_size=False, version=1, id=1),
    )
    monkeypatch.setattr(service, "_template_bank_account_id", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "log_print_job", lambda **kwargs: None)

    with pytest.raises(PDFNotSupportedError, match="papel continuo"):
        service.render_pdf("unknown_document", "doc-1", object(), "cacao")


@pytest.fixture
def continuous_document(app):
    """Documento real y plantilla continua predeterminada en la compañía cacao."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        document = SalesRequest(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"SR-CONT-{suffix}",
            customer_name="Cliente continuo",
        )
        database.session.add(document)
        database.session.flush()
        template = PrintTemplate(
            company_code="cacao",
            document_type="sales_request",
            code=f"CONT-{suffix}",
            name="Continua",
            template_body="<p>Documento continuo</p>",
            stylesheet_body=".print-document { width: 80mm; }",
            is_fixed_size=False,
            status="published",
            is_default=True,
        )
        database.session.add(template)
        database.session.commit()
        ids = str(document.id), template.id, template.code
    yield ids
    with app.app_context():
        database.session.execute(database.delete(PrintJobLog).where(PrintJobLog.template_id == ids[1]))
        database.session.delete(database.session.get(PrintTemplate, ids[1]))
        database.session.delete(database.session.get(SalesRequest, ids[0]))
        database.session.commit()


def test_preview_y_pdf_http_respetan_la_plantilla_continua(continuous_document, authenticated_client):
    """La vista previa es HTML continuo y la ruta PDF directa devuelve 409."""
    document_id, template_id, _ = continuous_document
    client = authenticated_client("admin")

    preview = client.get(f"/print/sales_request/{document_id}/preview?company=cacao&template_id={template_id}")
    pdf = client.get(f"/print/sales_request/{document_id}/pdf?company=cacao&template_id={template_id}")

    assert preview.status_code == 200
    body = preview.get_data(as_text=True)
    assert "Documento continuo" in body
    assert "size: letter" not in body and "size: A4" not in body
    assert "Exportar PDF" not in body
    assert pdf.status_code == 409


def test_barra_del_documento_oculta_pdf_si_la_predeterminada_es_continua(continuous_document, authenticated_client):
    """La acción genérica de documento consulta la plantilla efectiva."""
    document_id, _, _ = continuous_document
    client = authenticated_client("admin")

    response = client.get(f"/sales/sales-request/{document_id}")

    assert response.status_code == 200
    assert f"/print/sales_request/{document_id}/pdf" not in response.get_data(as_text=True)


def test_formulario_muestra_el_selector_traducible(app, authenticated_client):
    """El editor ofrece el checkbox fijo/continuo con traducción inglesa."""
    client = authenticated_client("admin")
    with app.app_context(), force_locale("en"):
        response = client.get("/admin/print-templates/new")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'name="is_fixed_size"' in body
    assert "Fixed paper size" in body


def test_alta_edicion_duplicado_y_publicacion_conservan_el_modo(app, authenticated_client, monkeypatch):
    """El ciclo administrativo completo mantiene is_fixed_size y versiones."""
    client = authenticated_client("admin")
    suffix = uuid4().hex[:8]
    code = f"CONT-ADMIN-{suffix}"
    payload = {
        "document_type": "sales_invoice",
        "company_code": "cacao",
        "code": code,
        "name": "Continua admin",
        "template_body": _template_body(),
        "stylesheet_body": ".ticket { width: 58mm; }",
        "paper_size": "b5",
        "orientation": "diagonal",
        "is_fixed_size": "0",
    }

    created = client.post("/admin/print-templates/new", data=payload)
    assert created.status_code in {301, 302, 303}
    with app.app_context():
        template = database.session.execute(select(PrintTemplate).filter_by(code=code)).scalar_one()
        template_id = template.id
        assert template.is_fixed_size is False

    duplicated = client.post(f"/admin/print-templates/{template_id}/duplicate")
    assert duplicated.status_code in {301, 302, 303}
    with app.app_context():
        copy = database.session.execute(
            select(PrintTemplate).filter_by(document_type="sales_invoice", code=f"{code}_copy")
        ).scalar_one()
        assert copy.is_fixed_size is False
        copy_id = copy.id

    edited = client.post(
        f"/admin/print-templates/{template_id}/edit",
        data={**payload, "name": "Continua editada", "paper_size": "letter", "orientation": "portrait"},
    )
    assert edited.status_code == 200
    with app.app_context():
        template = database.session.get(PrintTemplate, template_id)
        assert template.is_fixed_size is False
        version = database.session.execute(
            select(PrintTemplateVersion).filter_by(template_id=template_id).order_by(PrintTemplateVersion.id.desc())
        ).scalar_one()
        assert version.is_fixed_size is False

    monkeypatch.setattr(
        PrintService, "_render_pdf_document", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("PDF"))
    )
    published = client.post(f"/admin/print-templates/{copy_id}/publish")
    assert published.status_code in {301, 302, 303}
    with app.app_context():
        assert database.session.get(PrintTemplate, copy_id).status == "published"
        database.session.execute(
            database.delete(PrintTemplateVersion).where(PrintTemplateVersion.template_id.in_([template_id, copy_id]))
        )
        database.session.execute(database.delete(PrintTemplate).where(PrintTemplate.id.in_([template_id, copy_id])))
        database.session.commit()
