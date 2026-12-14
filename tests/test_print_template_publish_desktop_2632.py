# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Jos\u00e9 Moreno Reyes

"""Publicación de plantillas sin dependencias PDF en Desktop (#2632)."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import database
from cacao_accounting.printing import admin_routes
from cacao_accounting.printing.models import PrintTemplate
from cacao_accounting.printing.service import PrintService


def test_publica_plantilla_fija_en_desktop_sin_weasyprint(app, authenticated_client, monkeypatch):
    """Desktop valida el HTML y muestra confirmación sin requerir WeasyPrint."""
    client = authenticated_client("admin")
    code = f"DESKTOP-{uuid4().hex[:10].upper()}"
    with app.app_context():
        template = PrintTemplate(
            document_type="sales_invoice",
            code=code,
            name="Plantilla Desktop",
            template_body="<p>Documento de prueba</p>",
            status="draft",
            is_fixed_size=True,
        )
        database.session.add(template)
        database.session.commit()
        template_id = template.id

    monkeypatch.setattr(admin_routes, "is_desktop_mode", lambda: True)
    monkeypatch.setattr(
        PrintService,
        "_render_pdf_document",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Desktop no debe requerir WeasyPrint")),
    )

    response = client.post(f"/admin/print-templates/{template_id}/publish", follow_redirects=True)

    assert response.status_code == 200
    assert "Plantilla publicada." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.get(PrintTemplate, template_id).status == "published"
        database.session.delete(database.session.get(PrintTemplate, template_id))
        database.session.commit()
