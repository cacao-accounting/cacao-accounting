# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Alcance de compañía del administrador de plantillas de impresión.

#1828/#2198: en Cloud la clasificación o el rol de administración no conceden
compañías implícitas. Un administrador sin concesión sobre una compañía no
puede crear, publicar ni marcar como predeterminada una plantilla de esa
compañía, ni leer sus metadatos; las plantillas globales siguen siendo
configuración del sistema.
"""

from __future__ import annotations

import pytest

from cacao_accounting import create_app
from cacao_accounting.auth import proteger_passwd
from cacao_accounting.config import configuracion
from cacao_accounting.database import Entity, Roles, RolesUser, User, UserCompanyAccess, database
from cacao_accounting.printing.models import PrintTemplate

CONTRASENA = "plantillas-scope-2026"


@pytest.fixture
def impresion_cloud():
    """Aplicación Cloud con dos compañías y un administrador con rol admin."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "SECRET_KEY": "clave-estable-de-prueba",
        }
    )
    with application.app_context():
        database.create_all()
        from cacao_accounting.database import Currency

        if database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one_or_none() is None:
            database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        for code in ("alfa", "beta"):
            if database.session.execute(database.select(Entity).filter_by(code=code)).scalar_one_or_none() is None:
                database.session.add(
                    Entity(code=code, name=code, company_name=code, tax_id=f"J-{code.upper()}", currency="NIO", enabled=True)
                )
        rol = database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one_or_none()
        if rol is None:
            rol = Roles(name="admin", note="Administrador")
            database.session.add(rol)
        database.session.add(
            User(
                id="admin-scope",
                user="admin-scope",
                name="Admin Scope",
                password=proteger_passwd(CONTRASENA),
                active=True,
                classification="admin",
            )
        )
        database.session.flush()
        database.session.add(
            RolesUser(
                user_id="admin-scope",
                role_id=database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one().id,
                active=True,
            )
        )
        # Concesión exclusivamente sobre 'alfa'; 'beta' queda fuera del alcance.
        database.session.add(UserCompanyAccess(user_id="admin-scope", company_code="alfa"))
        database.session.add(
            PrintTemplate(
                company_code="beta",
                document_type="sales_invoice",
                code="BETA-INV",
                name="Factura beta",
                template_body="<p>Factura beta</p>",
                paper_size="letter",
                orientation="portrait",
                status="draft",
                is_system=False,
            )
        )
        database.session.commit()
    yield application
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def _cliente(application):
    client = application.test_client()
    client.post("/login", data={"usuario": "admin-scope", "acceso": CONTRASENA}, follow_redirects=True)
    return client


def _plantilla_beta(application):
    with application.app_context():
        return (database.session.execute(database.select(PrintTemplate).filter_by(code="BETA-INV")).scalar_one()).id


def test_crear_plantilla_de_compania_sin_concesion_deniega(impresion_cloud):
    """Crear una plantilla de una compañía no concedida responde 403."""
    cloud = impresion_cloud
    client = _cliente(cloud)

    response = client.post(
        "/admin/print-templates/new",
        data={
            "company_code": "beta",
            "document_type": "sales_invoice",
            "code": "NO-AUTORIZADA",
            "name": "Plantilla intrusa",
            "template_body": "<p>Factura</p>",
            "paper_size": "letter",
            "orientation": "portrait",
            "is_fixed_size": "1",
        },
    )

    assert response.status_code == 403
    with cloud.app_context():
        assert (
            database.session.execute(database.select(PrintTemplate).filter_by(code="NO-AUTORIZADA")).scalar_one_or_none()
            is None
        )


def test_crear_plantilla_global_se_permite(impresion_cloud):
    """Una plantilla global es configuración del sistema y el admin puede crearla."""
    cloud = impresion_cloud
    client = _cliente(cloud)

    response = client.post(
        "/admin/print-templates/new",
        data={
            "document_type": "sales_invoice",
            "code": "GLOBAL-INV",
            "name": "Plantilla global",
            "template_body": "<p>Factura</p>",
            "paper_size": "letter",
            "orientation": "portrait",
            "is_fixed_size": "1",
        },
    )

    assert response.status_code in {301, 302, 303}
    with cloud.app_context():
        global_template = database.session.execute(
            database.select(PrintTemplate).filter_by(code="GLOBAL-INV")
        ).scalar_one_or_none()
        assert global_template is not None
        assert global_template.company_code is None


@pytest.mark.parametrize("accion", ["publish", "set-default", "duplicate", "archive", "versions", "preview"])
def test_operaciones_sobre_plantilla_de_otra_compania_deniegan(impresion_cloud, accion):
    """Ninguna operación sobre la plantilla de otra compañía es accesible."""
    client = _cliente(impresion_cloud)
    template_id = _plantilla_beta(impresion_cloud)

    response = getattr(client, "post" if accion in {"publish", "set-default", "duplicate", "archive"} else "get")(
        f"/admin/print-templates/{template_id}/{accion}"
    )

    assert response.status_code == 403


def test_listado_no_expone_plantillas_de_otra_compania(impresion_cloud):
    """El listado oculta los metadatos de plantillas de compañías no concedidas."""
    client = _cliente(impresion_cloud)

    response = client.get("/admin/print-templates")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert "BETA-INV" not in cuerpo
    assert "Factura beta" not in cuerpo
