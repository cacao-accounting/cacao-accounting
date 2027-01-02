# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2861: logo global del sitio en login, navbar, contexto de impresión y PDF."""

from __future__ import annotations

import json
import os
import struct
import sys
import zlib
from io import BytesIO
from pathlib import Path

import pytest
from flask import g, render_template
from flask_babel import force_locale

from cacao_accounting.database import CacaoConfig, database
from cacao_accounting.printing import pdf as pdf_module
from cacao_accounting.printing.context import (
    build_common_context,
    build_sales_invoice_sample_context,
    build_purchase_invoice_sample_context,
)
from cacao_accounting.printing.models import PrintTemplate
from cacao_accounting.printing.seed import SEED_TEMPLATE_VERSION, seed_print_templates
from cacao_accounting.printing.service import PrintService
from cacao_accounting.site_branding import (
    SITE_LOGO_CONFIG_KEY,
    clear_site_logo,
    current_logo_absolute_url,
    get_site_logo,
    pdf_logo_assets,
    save_site_logo,
    site_logo_dark_url,
    site_logo_is_custom,
    site_logo_url,
)


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Genera un PNG real con dimensiones y color sólidos para probar cargas."""
    row = b"\x00" + bytes(rgb) * width
    raw = row * height
    signature = b"\x89PNG\r\n\x1a\n"

    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return signature + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


RED_LOGO = _png(1, 1, (220, 38, 38))
BLUE_LOGO = _png(3, 2, (37, 99, 235))
DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


@pytest.fixture
def branding_storage(app, tmp_path):
    """Aísla el almacenamiento de logos y temporales en cada prueba."""
    app.config["SITE_BRANDING_FOLDER"] = str(tmp_path / "branding")
    app.config["UPLOAD_FOLDER"] = str(tmp_path / "uploads")
    yield tmp_path
    with app.app_context():
        database.session.expire_all()


def _get(client, path: str):
    """Ejecuta un GET limpiando la caché de usuario del contexto de prueba."""
    g.pop("_login_user", None)
    return client.get(path)


def _upload(client, filename: str, payload: bytes, content_type: str = "image/png"):
    """Envía el formulario administrativo del logo."""
    g.pop("_login_user", None)
    return client.post(
        "/settings/site-branding",
        data={"logo": (BytesIO(payload), filename, content_type)},
        content_type="multipart/form-data",
    )


def _anonymous_get(app, client, path: str):
    """Simula una petición sin sesión aunque el test haya usado otro cliente."""
    del app
    return _get(client, path)


def _logo_filename() -> str:
    """Devuelve el nombre activo del logo configurado."""
    logo = get_site_logo()
    assert logo is not None
    return logo.filename


def test_configuracion_de_logo_actualiza_login_navbar_y_recurso_publico(app, client, authenticated_client, branding_storage):
    """El logo guardado se sirve públicamente y sustituye al branding de Cacao."""
    admin = authenticated_client("admin")
    assert _get(admin, "/settings").status_code == 200
    assert "/settings/site-branding" in _get(admin, "/settings").get_data(as_text=True)

    response = _upload(admin, "logo-prueba.png", RED_LOGO)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/settings/site-branding")

    with app.app_context():
        logo = get_site_logo()
        assert logo is not None
        filename = logo.filename
        assert logo.path.is_file()
        assert logo.path.read_bytes() == RED_LOGO

    login_page = _anonymous_get(app, client, "/login")
    assert login_page.status_code == 200
    login_html = login_page.get_data(as_text=True)
    assert f'src="/site-logo/{filename}"' in login_html
    assert 'src="/static/media/brand.svg' not in login_html

    home = _get(admin, "/settings")
    assert home.status_code == 200
    assert f'src="/site-logo/{filename}"' in home.get_data(as_text=True)

    public_logo = _get(client, f"/site-logo/{filename}")
    assert public_logo.status_code == 200
    assert public_logo.data == RED_LOGO
    assert public_logo.content_type == "image/png"
    assert "immutable" in public_logo.headers["Cache-Control"]

    assert _get(client, "/site-logo/logo-0000000000000000.png").status_code == 404
    assert _get(client, "/site-logo/../settings").status_code == 404


def test_cambiar_y_quitar_logo_refleja_los_tres_lugares_sin_cache_vieja(app, client, authenticated_client, branding_storage):
    """Cada cambio genera una URL nueva y quitar el logo restaura el fallback."""
    admin = authenticated_client("admin")
    assert _upload(admin, "rojo.png", RED_LOGO).status_code == 302
    with app.app_context():
        first = _logo_filename()

    assert _upload(admin, "azul.png", BLUE_LOGO).status_code == 302
    with app.app_context():
        second = _logo_filename()
    assert second != first

    login_html = _anonymous_get(app, client, "/login").get_data(as_text=True)
    nav_html = _get(admin, "/settings").get_data(as_text=True)
    assert f'src="/site-logo/{second}"' in login_html
    assert f'src="/site-logo/{second}"' in nav_html
    assert _get(client, f"/site-logo/{first}").status_code == 404
    assert _get(client, f"/site-logo/{second}").data == BLUE_LOGO

    g.pop("_login_user", None)
    removed = admin.post("/settings/site-branding", data={"action": "remove"})
    assert removed.status_code == 302
    with app.app_context():
        assert get_site_logo() is None
    with app.test_request_context("/", base_url="http://localhost"):
        assert build_sales_invoice_sample_context()["current_logo"] == "http://localhost/static/media/brand.svg"
    fallback_login = _anonymous_get(app, client, "/login").get_data(as_text=True)
    fallback_nav = _get(admin, "/settings").get_data(as_text=True)
    assert "/static/media/brand.svg?v=" in fallback_login
    assert "/static/media/brand.svg?v=" in fallback_nav
    assert _get(client, f"/site-logo/{second}").status_code == 404


def test_configuracion_de_logo_rechaza_contenido_invalido_y_respeta_admin(app, authenticated_client, branding_storage):
    """La carga valida el contenido real, impide SVG/HTML y exige administrador."""
    admin = authenticated_client("admin")
    invalid = _upload(admin, "falso.png", b"<html><body>no es imagen</body></html>")
    assert invalid.status_code == 200
    assert "no permitido" in invalid.get_data(as_text=True).lower()
    with app.app_context():
        assert get_site_logo() is None
        assert (
            database.session.execute(
                database.select(CacaoConfig.value).filter_by(key=SITE_LOGO_CONFIG_KEY)
            ).scalar_one_or_none()
            is None
        )

    svg = _upload(admin, "logo.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "image/svg+xml")
    assert svg.status_code == 200
    assert "Formato de imagen no permitido" in svg.get_data(as_text=True)
    with app.app_context():
        assert get_site_logo() is None

    restricted = _get(authenticated_client("reader"), "/settings/site-branding")
    assert restricted.status_code == 403


def test_configuracion_de_logo_renderiza_en_ingles(app, branding_storage):
    """La pantalla administrativa nueva tiene traducciones al inglés."""
    with app.test_request_context("/settings/site-branding"), force_locale("en"):
        html = render_template("admin/site_branding.html", site_logo=None)
    assert "Site logo" in html
    assert "The default Cacao Accounting logo is being used." in html
    assert "Allowed formats: PNG, JPG or WEBP. Maximum size: 2 MB." in html


def test_contexto_de_impresion_resuelve_url_absoluta_y_respeta_base_publica(app, authenticated_client, branding_storage):
    """`current_logo` es URL absoluta en muestras y documentos con logo o fallback."""
    admin = authenticated_client("admin")
    assert _upload(admin, "logo.png", RED_LOGO).status_code == 302
    with app.app_context():
        filename = _logo_filename()

    with app.test_request_context("/", base_url="http://localhost"):
        common = build_common_context("cacao", "Admin")
        sample = build_sales_invoice_sample_context()
        purchase_sample = build_purchase_invoice_sample_context()
    expected = f"http://localhost/site-logo/{filename}"
    assert common["current_logo"] == expected
    assert sample["current_logo"] == expected
    assert purchase_sample["current_logo"] == expected

    app.config["PUBLIC_BASE_URL"] = "https://erp.example.test"
    with app.test_request_context("/", base_url="http://internal:8080/"):
        common = build_common_context("cacao", "Admin")
    assert common["current_logo"] == f"https://erp.example.test/site-logo/{filename}"

    app.config.pop("PUBLIC_BASE_URL", None)
    with app.test_request_context("/", base_url="http://localhost"):
        html = PrintService().render_preview_html("sales_invoice", None, admin_session_user(app), "cacao", sample=True)
    assert f'<img src="{expected}" alt="Logo"' in html
    assert "company-logo" in html


def admin_session_user(app):
    """Devuelve un usuario real para el servicio de impresión en muestras."""
    from cacao_accounting.database import User

    with app.app_context():
        return database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()


def test_plantillas_de_sistema_incluyen_logo_sin_pisar_plantillas_personalizadas(app, branding_storage):
    """El seed actualiza las plantillas de sistema y conserva las personalizadas."""
    with app.app_context():
        seed_print_templates()
        system_template = database.session.execute(
            database.select(PrintTemplate).filter_by(
                company_code=None,
                document_type="sales_invoice",
                code="system_default_sales_invoice",
            )
        ).scalar_one()
        assert system_template.version == SEED_TEMPLATE_VERSION
        assert "current_logo" in system_template.template_body
        assert "company-logo" in system_template.stylesheet_body

        custom = PrintTemplate(
            company_code="cacao",
            document_type="sales_invoice",
            code="factura-personalizada-2861",
            name="Factura personalizada",
            template_body="<p>Personalizada {{ current_logo }}</p>",
            stylesheet_body="",
            status="published",
            is_system=False,
            is_default=False,
            version=1,
        )
        database.session.add(custom)
        database.session.commit()
        seed_print_templates()
        database.session.refresh(custom)
        assert custom.template_body == "<p>Personalizada {{ current_logo }}</p>"


def test_pdf_recibe_allowlist_del_logo_configurado(app, authenticated_client, branding_storage, monkeypatch):
    """El proceso hijo de PDF recibe solo la ruta exacta del logo activo."""
    admin = authenticated_client("admin")
    assert _upload(admin, "logo.png", RED_LOGO).status_code == 302
    with app.app_context():
        logo = get_site_logo()
        assert logo is not None
        filename = logo.filename
        expected_local = str(logo.path)

    captured: dict[str, bytes] = {}

    class _Result:
        stdout = b"%PDF-1.7"

    def _fake_run(*args, **kwargs):
        captured["input"] = kwargs["input"]
        return _Result()

    monkeypatch.setattr(pdf_module.subprocess, "run", _fake_run)
    with app.test_request_context("/", base_url="http://localhost/"):
        result = pdf_module.render_pdf(f'<p><img src="http://localhost/site-logo/{filename}" alt="Logo"></p>')

    assert result.startswith(b"%PDF-")
    header = json.loads(captured["input"].decode("utf-8").splitlines()[0])
    assert header[0] == "http://localhost/"
    assert header[2] == {f"/site-logo/{filename}": expected_local}


_WEASYPRINT_AVAILABLE = False
if sys.platform != "win32":
    try:
        from weasyprint import HTML  # noqa: F401
        from weasyprint.urls import URLFetcher  # noqa: F401
    except (ImportError, OSError):
        _WEASYPRINT_AVAILABLE = False
    else:
        _WEASYPRINT_AVAILABLE = True


@pytest.mark.skipif(not _WEASYPRINT_AVAILABLE, reason="WeasyPrint native runtime is unavailable.")
def test_fetcher_pdf_resuelve_solo_logo_autorizado_aunque_cambie_el_dominio(app, authenticated_client, branding_storage):
    """El logo configurado se resuelve localmente sin abrir rutas ni hosts arbitrarios."""
    admin = authenticated_client("admin")
    assert _upload(admin, "logo.png", RED_LOGO).status_code == 302
    with app.app_context():
        logo = get_site_logo()
        assert logo is not None
        allowlist = {f"/site-logo/{logo.filename}": str(logo.path)}
        from cacao_accounting.printing.pdf_worker import _PrintPDFURLFetcher

        worker = _PrintPDFURLFetcher("http://internal:8080/", app.static_folder, allowlist)
        resource = worker(f"https://public.example.test/site-logo/{logo.filename}")
        try:
            assert resource.read() == RED_LOGO
        finally:
            resource.close()
        for url in (
            "https://public.example.test/site-logo/logo-0000000000000000.png",
            f"file:///{logo.path}",
            "http://evil.example/static/media/brand.svg",
            "http://internal:8080/settings/site-branding",
        ):
            with pytest.raises(ValueError, match="outside the application static assets"):
                worker(url)


@pytest.mark.skipif(not _WEASYPRINT_AVAILABLE, reason="WeasyPrint native runtime is unavailable.")
def test_pdf_real_de_factura_con_logo_del_sitio(app, authenticated_client, branding_storage):
    """La plantilla de factura con logo configurado genera un PDF real."""
    from cacao_accounting.printing.seed import ROOT_TEMPLATE_MAP

    admin = authenticated_client("admin")
    assert _upload(admin, "logo.png", RED_LOGO).status_code == 302
    with app.test_request_context("/", base_url="http://localhost/"):
        assert PrintService().validate_template(
            ROOT_TEMPLATE_MAP["invoice"],
            "",
            "sales_invoice",
            validate_pdf=True,
        )


def test_save_site_logo_directo_y_contexto_de_error_controlado(app, branding_storage, monkeypatch):
    """El servicio de dominio valida, guarda y revierte si falla la persistencia."""
    from cacao_accounting.site_branding import SiteBrandingError

    class _Upload:
        def __init__(self, filename: str, payload: bytes) -> None:
            self.filename = filename
            self.stream = BytesIO(payload)

    folder = branding_storage / "branding"
    with app.app_context():
        logo = save_site_logo(_Upload("directo.png", _png(2, 1, (16, 185, 129))))
        assert logo.filename.startswith("logo-")
        assert logo.filename.endswith(".png")
        assert get_site_logo() is not None
        assert (
            database.session.execute(database.select(CacaoConfig.value).filter_by(key=SITE_LOGO_CONFIG_KEY)).scalar_one()
            == logo.filename
        )
        assert current_logo_absolute_url().startswith(f"http://localhost/site-logo/{logo.filename}")

        with pytest.raises(SiteBrandingError):
            save_site_logo(None)
        with pytest.raises(SiteBrandingError):
            save_site_logo(_Upload("falso.png", b"no es una imagen"))
        with pytest.raises(SiteBrandingError):
            save_site_logo(_Upload("grande.png", b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024)))

        def _failing_persist(value):
            del value
            raise RuntimeError("fallo controlado")

        import importlib

        branding_module = importlib.import_module("cacao_accounting.site_branding")
        monkeypatch.setattr(branding_module, "_persist_logo_value", _failing_persist)
        with pytest.raises(RuntimeError):
            save_site_logo(_Upload("fallido.png", BLUE_LOGO))
        assert get_site_logo() is not None
        assert get_site_logo().filename == logo.filename
        assert {path.name for path in folder.iterdir()} == {logo.filename}


def test_logo_degrada_sin_romper_login_si_falla_la_consulta_de_configuracion(app, branding_storage, monkeypatch):
    """Un esquema ausente o una consulta fallida mantienen el branding de Cacao."""
    import importlib

    from sqlalchemy.exc import SQLAlchemyError

    branding_module = importlib.import_module("cacao_accounting.site_branding")

    class _BrokenSession:
        def execute(self, *args, **kwargs):
            del args, kwargs
            raise SQLAlchemyError("esquema no inicializado")

        def rollback(self):
            raise SQLAlchemyError("rollback no disponible")

    class _BrokenDatabase:
        def __init__(self) -> None:
            self.session = _BrokenSession()

        def select(self, *args, **kwargs):
            del args, kwargs
            return self

        def filter_by(self, *args, **kwargs):
            del args, kwargs
            return self

    monkeypatch.setattr(branding_module, "database", _BrokenDatabase())
    assert get_site_logo() is None
    assert current_logo_absolute_url().startswith("http://localhost/static/media/brand.svg")


def test_logo_tamperizado_o_archivo_ausente_cae_al_fallback(app, branding_storage):
    """Un nombre no válido o un archivo borrado no rompen la página ni el PDF."""
    from cacao_accounting.config_values import set_config_value

    with app.app_context():
        set_config_value(SITE_LOGO_CONFIG_KEY, "../secreto.png")
        database.session.commit()
        assert get_site_logo() is None
        assert clear_site_logo() is True

        set_config_value(SITE_LOGO_CONFIG_KEY, "logo-0123456789abcdef.png")
        database.session.commit()
        assert get_site_logo() is None
        assert clear_site_logo() is True
        assert clear_site_logo() is False
        assert current_logo_absolute_url().startswith("http://localhost/static/media/brand.svg")
        assets = pdf_logo_assets()
        assert "/static/media/brand.svg" in assets
        assert Path(assets["/static/media/brand.svg"]).is_file()


def test_lectura_de_logo_no_crea_carpeta_ni_propaga_fallos_de_disco(app, branding_storage):
    """Leer un logo configurado inexistente no crea la carpeta ni rompe la página."""
    from cacao_accounting.config_values import set_config_value

    folder = branding_storage / "branding"
    with app.app_context():
        set_config_value(SITE_LOGO_CONFIG_KEY, "logo-0123456789abcdef.png")
        database.session.commit()
        assert get_site_logo() is None
        assert not folder.exists()
        assert site_logo_url().startswith("/static/media/brand.svg")

        blocker = branding_storage / "blocker"
        blocker.write_text("no es una carpeta", encoding="utf-8")
        app.config["SITE_BRANDING_FOLDER"] = str(blocker / "branding")
        assert get_site_logo() is None
        assert site_logo_url().startswith("/static/media/brand.svg")
        assert "/static/media/brand.svg" in pdf_logo_assets()


def test_logo_se_resuelve_una_sola_vez_por_peticion_y_se_invalida_al_cambiar(app, branding_storage):
    """Cada petición lee la configuración una vez y un cambio se refleja sin caché."""
    from sqlalchemy import event

    class _Upload:
        def __init__(self, filename: str, payload: bytes) -> None:
            self.filename = filename
            self.stream = BytesIO(payload)

    def _config_reads(statements: list[str]) -> list[str]:
        return [
            statement
            for statement in statements
            if "cacao_config" in statement.lower() and statement.lstrip().upper().startswith("SELECT")
        ]

    with app.app_context():
        first = save_site_logo(_Upload("rojo.png", RED_LOGO))
        statements: list[str] = []

        def _record(connection, cursor, statement, parameters, context, executemany):
            del connection, cursor, parameters, context, executemany
            statements.append(statement)

        engine = database.engine
        event.listen(engine, "before_cursor_execute", _record)
        try:
            with app.test_request_context("/"):
                assert site_logo_url() == f"/site-logo/{first.filename}"
                assert site_logo_dark_url() == f"/site-logo/{first.filename}"
                assert site_logo_is_custom() is True
                assert current_logo_absolute_url().endswith(f"/site-logo/{first.filename}")
            assert len(_config_reads(statements)) == 1

            statements.clear()
            with app.test_request_context("/"):
                assert site_logo_is_custom() is True
            assert len(_config_reads(statements)) == 1

            with app.test_request_context("/"):
                assert site_logo_url() == f"/site-logo/{first.filename}"
                second = save_site_logo(_Upload("azul.png", BLUE_LOGO))
                assert site_logo_url() == f"/site-logo/{second.filename}"
                assert site_logo_is_custom() is True
        finally:
            event.remove(engine, "before_cursor_execute", _record)


@pytest.mark.skipif(DESKTOP, reason="La auditoría de configuración solo está activa en modo cloud.")
def test_cambio_de_logo_queda_auditado_con_controles_activos(app, authenticated_client, branding_storage):
    """Guardar y quitar el logo deja rastro auditado con el actor responsable."""
    from cacao_accounting.database import AuditTrail

    def _config_audit_rows():
        return database.session.execute(database.select(AuditTrail).filter_by(document_type="cacao_config")).scalars().all()

    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    admin = authenticated_client("admin")
    assert _upload(admin, "logo.png", RED_LOGO).status_code == 302
    with app.app_context():
        filename = _logo_filename()
        rows = _config_audit_rows()
        assert [row.action for row in rows] == ["created"]
        assert filename in (rows[0].after_json or "")
        assert rows[0].actor_name

    g.pop("_login_user", None)
    assert admin.post("/settings/site-branding", data={"action": "remove"}).status_code == 302
    with app.app_context():
        rows = _config_audit_rows()
        assert sorted(row.action for row in rows) == ["created", "updated"]
        assert any(filename in (row.before_json or "") for row in rows)
        assert all(row.actor_name for row in rows)


def test_logo_degrada_si_la_sesion_lanza_error_no_sqlalchemy(app, branding_storage, monkeypatch):
    """Un fallo de sesión fuera de SQLAlchemy mantiene el branding de Cacao."""
    import importlib

    branding_module = importlib.import_module("cacao_accounting.site_branding")

    class _BrokenSession:
        def execute(self, *args, **kwargs):
            del args, kwargs
            raise RuntimeError("La aplicación actual no está registrada con esta instancia de SQLAlchemy")

        def rollback(self):
            raise RuntimeError("rollback no disponible")

    class _BrokenDatabase:
        def __init__(self) -> None:
            self.session = _BrokenSession()

        def select(self, *args, **kwargs):
            del args, kwargs
            return self

        def filter_by(self, *args, **kwargs):
            del args, kwargs
            return self

    monkeypatch.setattr(branding_module, "database", _BrokenDatabase())
    assert get_site_logo() is None
    assert site_logo_url().startswith("/static/media/brand.svg")
    assert current_logo_absolute_url().startswith("http://localhost/static/media/brand.svg")
