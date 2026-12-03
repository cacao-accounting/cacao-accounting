# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1911: las tablas fiscales de administración muestran etiquetas traducidas."""

from __future__ import annotations

import re
from uuid import uuid4

import pytest
from flask_babel import force_locale

from cacao_accounting.database import Modules, Tax, TaxTemplate, TaxTemplateItem, database


@pytest.fixture
def admin_modulo(app):
    """Habilita el módulo administrativo y restaura la configuración previa."""
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        created = module is None
        previous_enabled = None if created else module.enabled
        if created:
            database.session.add(Modules(module="admin", default=False, enabled=True))
        else:
            module.enabled = True
        database.session.commit()
    yield
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if module is not None:
            if created:
                database.session.delete(module)
            else:
                module.enabled = previous_enabled
            database.session.commit()


@pytest.fixture
def datos_fiscales(admin_modulo):
    """Crea un impuesto y una plantilla de compra y los elimina al terminar."""
    impuesto, plantilla = _datos_fiscales()
    yield impuesto, plantilla
    database.session.execute(database.delete(TaxTemplateItem).where(TaxTemplateItem.tax_template_id == plantilla.id))
    database.session.execute(database.delete(TaxTemplate).where(TaxTemplate.id == plantilla.id))
    database.session.execute(database.delete(Tax).where(Tax.id == impuesto.id))
    database.session.commit()


def _texto_visible(html: str) -> str:
    """Devuelve texto renderizado sin depender de atributos ni estructura de celdas."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _datos_fiscales() -> tuple[Tax, TaxTemplate]:
    """Crea un impuesto porcentual y una plantilla de compra con una fila."""
    sufijo = uuid4().hex[:8]
    with database.session.begin():
        impuesto = Tax(
            name=f"Impuesto {sufijo}",
            tax_type="percentage",
            applies_to="both",
            rate=10,
            is_active=True,
        )
        plantilla = TaxTemplate(
            name=f"Plantilla {sufijo}",
            company="cacao",
            template_type="buying",
            is_active=True,
        )
        database.session.add_all([impuesto, plantilla])
        database.session.flush()
        item = TaxTemplateItem(
            tax_template_id=plantilla.id,
            tax_id=impuesto.id,
            sequence=10,
            calculation_base="net_document",
            behavior="additive",
        )
        database.session.add(item)
        database.session.flush()
    return impuesto, plantilla


def test_lista_de_impuestos_traduce_tipo_y_aplicacion(authenticated_client, datos_fiscales):
    """La tabla no imprime los códigos ``percentage``/``both``."""
    impuesto, _ = datos_fiscales
    client = authenticated_client("admin")

    response = client.get("/settings/taxes")

    assert response.status_code == 200
    body = _texto_visible(response.get_data(as_text=True))
    assert impuesto.name in body
    assert "Porcentaje" in body
    assert "Compra y venta" in body
    assert "percentage" not in body
    assert "both" not in body


def test_lista_de_impuestos_traduce_monto_fijo_al_ingles(app, authenticated_client, datos_fiscales):
    """La etiqueta de tipo de impuesto aparece correctamente traducida en inglés."""
    impuesto, _ = datos_fiscales
    with database.session.begin():
        database.session.get(Tax, impuesto.id).tax_type = "fixed"

    with app.app_context(), force_locale("en"):
        response = authenticated_client("admin").get("/settings/taxes")

    assert response.status_code == 200
    body = _texto_visible(response.get_data(as_text=True))
    assert impuesto.name in body
    assert "Fixed amount" in body
    assert "Amount fijo" not in body


def test_plantilla_y_filas_traducen_tipo_base_y_comportamiento(authenticated_client, datos_fiscales):
    """Plantilla e ítems muestran Compra, Documento neto y Aditivo."""
    _, plantilla = datos_fiscales
    client = authenticated_client("admin")

    listado = client.get("/settings/tax-templates")
    items = client.get(f"/settings/tax-templates/{plantilla.id}/items")

    assert listado.status_code == 200
    listado_text = _texto_visible(listado.get_data(as_text=True))
    assert plantilla.name in listado_text
    assert "Compra" in listado_text
    assert items.status_code == 200
    items_text = _texto_visible(items.get_data(as_text=True))
    assert "Documento neto" in items_text
    assert "Aditivo" in items_text
    assert "net_document" not in items_text
    assert "additive" not in items_text


def test_fila_con_impuesto_inactivo_muestra_su_nombre(authenticated_client, datos_fiscales):
    """Una fila histórica con impuesto desactivado no imprime el ULID técnico."""
    impuesto, plantilla = datos_fiscales
    with database.session.begin():
        database.session.get(Tax, impuesto.id).is_active = False

    response = authenticated_client("admin").get(f"/settings/tax-templates/{plantilla.id}/items")

    body = _texto_visible(response.get_data(as_text=True))
    assert response.status_code == 200
    assert impuesto.name in body
    assert impuesto.id not in body
