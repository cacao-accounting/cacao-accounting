# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""La generación de PDFs no debe solicitar recursos arbitrarios al servidor."""

from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from cacao_accounting.printing.service import PrintService
from cacao_accounting.printing.pdf_worker import _PrintPDFURLFetcher

DATA_SVG_URI = (
    "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSIxIiBoZWlnaHQ9IjEiPjwvc3ZnPg=="
)

try:
    # ``weasyprint`` carga el runtime nativo (Pango/Cairo); ``weasyprint.urls``
    # por sí solo no lo hace y dejaba ejecutar el test cuando faltaban las
    # librerías del sistema, provocando un OSError en vez de un skip.
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher
except (ImportError, OSError):
    _WEASYPRINT_AVAILABLE = False
else:
    _WEASYPRINT_AVAILABLE = HTML is not None and URLFetcher is not None

pytestmark = [
    pytest.mark.skipif(not _WEASYPRINT_AVAILABLE, reason="WeasyPrint native runtime is unavailable."),
    # En Windows faltan las bibliotecas nativas de WeasyPrint y la creación de
    # symlinks requiere privilegios administrativos; la regresión es de la
    # canalización Linux de CI y no puede ejecutarse en esa plataforma.
    pytest.mark.skipif(sys.platform == "win32", reason="WeasyPrint native runtime and symlinks are unavailable on Windows."),
]


def test_pdf_rechaza_http_y_conserva_static_local(app):
    """El PDF usa logo estático local y no contacta una URL controlada por plantilla."""
    solicitudes = []

    class ResourceHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            solicitudes.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"internal response")

        def log_message(self, *_args):
            pass

    servidor = ThreadingHTTPServer(("127.0.0.1", 0), ResourceHandler)
    hilo = Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    base_url = f"http://127.0.0.1:{servidor.server_port}/"
    html = (
        "<html><body>"
        f'<style>@import url("{base_url}remote.css"); body {{ background-image: url("{base_url}css-image"); }}</style>'
        f'<img src="{base_url}internal-secret">'
        '<img src="/static/media/brand.svg" alt="Cacao">'
        f'<img src="{DATA_SVG_URI}">'
        "</body></html>"
    )

    try:
        with app.test_request_context("/", base_url=base_url):
            pdf = PrintService()._render_pdf_document(html)

        assert pdf.startswith(b"%PDF")
        assert solicitudes == []
    finally:
        servidor.shutdown()
        hilo.join(timeout=5)
        servidor.server_close()


def test_pdf_fetcher_entrega_svg_estatico_y_data_uri(app):
    """El fetcher conserva los recursos locales necesarios para las plantillas."""
    with app.app_context():
        fetcher = _PrintPDFURLFetcher("http://localhost/", app.static_folder)
        static_resource = fetcher("http://localhost/static/media/brand.svg")
        data_resource = fetcher(DATA_SVG_URI)
        try:
            assert b"<svg" in static_resource.read()
            assert data_resource.content_type == "image/svg+xml"
            assert b"<svg" in data_resource.read()
        finally:
            static_resource.close()
            data_resource.close()


def test_pdf_fetcher_rechaza_hosts_esquemas_y_rutas_ajenos(app):
    """Solo se admiten datos inline y archivos dentro del static local."""
    with app.app_context():
        fetcher = _PrintPDFURLFetcher("http://localhost/", app.static_folder)

        for url in (
            "http://evil.example/static/media/brand.svg",
            "https://localhost/static/media/brand.svg",
            "https://evil.example/static/media/brand.svg",
            "http://localhost:443/static/media/brand.svg",
            "file:///etc/passwd",
            "http://localhost/admin/users",
            "http://localhost/static/../../etc/passwd",
        ):
            with pytest.raises(ValueError, match="outside the application static assets"):
                fetcher(url)


def test_pdf_fetcher_rechaza_symlink_que_escapa_de_static(tmp_path):
    """A symlink inside static cannot expose a file outside the asset tree."""
    static_root = tmp_path / "static"
    static_root.mkdir()
    outside_file = tmp_path / "private.txt"
    outside_file.write_text("secret", encoding="utf-8")
    (static_root / "escape.txt").symlink_to(outside_file)
    fetcher = _PrintPDFURLFetcher("http://localhost/", str(static_root))

    with pytest.raises(ValueError, match="outside the application static assets"):
        fetcher("http://localhost/static/escape.txt")


def test_failed_pdf_child_releases_slot(app, monkeypatch):
    """Un fallo del hijo no deja ocupada la única plaza de impresión."""
    from cacao_accounting.printing import pdf
    from cacao_accounting.printing.exceptions import TemplateValidationError

    with app.test_request_context("/"):
        with monkeypatch.context() as patch:
            patch.setattr(pdf, "_COMMAND", (sys.executable, "-I", "-c", "raise SystemExit(1)"))
            with pytest.raises(TemplateValidationError):
                pdf.render_pdf("<p>Fallará</p>")
        assert pdf.pdf_available()
        assert pdf.render_pdf("<p>Segundo documento</p>").startswith(b"%PDF-")
