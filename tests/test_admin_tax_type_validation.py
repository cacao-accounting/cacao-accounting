# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes
"""#1685: los impuestos solo aceptan tipos de cálculo conocidos.

Escenario de negocio: un administrador crea un impuesto desde
``/settings/taxes``. Un ``tax_type`` manipulado fuera de ``percentage`` o
``fixed`` no debe persistirse ni calcularse como porcentaje por defecto. El
contrato se aplica tanto en la ruta administrativa como en el modelo y en la
conversión de plantillas hacia el motor fiscal.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import update

from cacao_accounting.database import Modules, SalesInvoice, Tax, TaxTemplate, TaxTemplateItem, database
from cacao_accounting.fiscal_persistence_service import calculate_document_total_with_taxes

MENSAJES_TIPO_INVALIDO = (
    "El tipo de impuesto seleccionado no es válido.",
    "The selected tax type is not valid.",
)


@pytest.fixture
def modulo_admin_activo(app):
    """Habilita el módulo admin para las rutas de configuración y restaura su estado al salir."""
    with app.app_context():
        modulo = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if modulo is None:
            modulo = Modules(module="admin", default=False, enabled=True)
            database.session.add(modulo)
            fue_creado = True
            estado_previo = True
        else:
            fue_creado = False
            estado_previo = modulo.enabled
            modulo.enabled = True
        database.session.commit()

    yield

    with app.app_context():
        modulo = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if modulo is not None:
            if fue_creado:
                database.session.delete(modulo)
            else:
                modulo.enabled = estado_previo
            database.session.commit()


def test_admin_rechaza_tipo_de_impuesto_desconocido(app, authenticated_client, modulo_admin_activo):
    """Un tipo manipulado responde con error y no crea el impuesto."""
    nombre = f"Impuesto inválido {uuid4().hex[:8]}"
    cliente = authenticated_client()

    respuesta = cliente.post(
        "/settings/taxes",
        data={
            "name": nombre,
            "rate": "15",
            "tax_type": "otro",
            "applies_to": "both",
            "is_active": "on",
        },
        follow_redirects=True,
    )

    assert respuesta.status_code == 200
    html = respuesta.get_data(as_text=True)
    assert any(mensaje in html for mensaje in MENSAJES_TIPO_INVALIDO)
    with app.app_context():
        assert database.session.execute(database.select(Tax).filter_by(name=nombre)).scalar_one_or_none() is None


@pytest.mark.parametrize(
    ("tasa", "mensaje"),
    (
        ("abc", "El campo rate debe ser un número válido."),
        ("Infinity", "El campo rate debe ser un número finito."),
        ("NaN", "El campo rate debe ser un número finito."),
    ),
)
def test_admin_rechaza_tasa_malformada_sin_persistir(app, authenticated_client, modulo_admin_activo, tasa: str, mensaje: str):
    """#2387: una tasa inválida responde validación, no 500, y no crea Tax."""
    nombre = f"Impuesto tasa inválida {uuid4().hex[:8]}"
    cliente = authenticated_client()

    respuesta = cliente.post(
        "/settings/taxes",
        data={
            "name": nombre,
            "rate": tasa,
            "tax_type": "percentage",
            "applies_to": "both",
            "is_active": "on",
        },
        follow_redirects=True,
    )

    assert respuesta.status_code == 200
    assert mensaje in respuesta.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(database.select(Tax).filter_by(name=nombre)).scalar_one_or_none() is None

    # La sesión queda utilizable: la siguiente alta válida se persiste.
    valido = f"Impuesto posterior {uuid4().hex[:8]}"
    try:
        respuesta_valida = cliente.post(
            "/settings/taxes",
            data={
                "name": valido,
                "rate": "15",
                "tax_type": "percentage",
                "applies_to": "both",
                "is_active": "on",
            },
        )
        assert respuesta_valida.status_code == 302
        with app.app_context():
            impuesto = database.session.execute(database.select(Tax).filter_by(name=valido)).scalar_one()
            database.session.delete(impuesto)
            database.session.commit()
    finally:
        with app.app_context():
            impuesto = database.session.execute(database.select(Tax).filter_by(name=valido)).scalar_one_or_none()
            if impuesto is not None:
                database.session.delete(impuesto)
                database.session.commit()


@pytest.mark.parametrize(("tipo", "tasa"), (("percentage", "15"), ("fixed", "25")))
def test_admin_persiste_los_tipos_de_impuesto_soportados(app, authenticated_client, modulo_admin_activo, tipo, tasa):
    """Los dos tipos ofrecidos por la interfaz siguen guardándose."""
    nombre = f"Impuesto válido {uuid4().hex[:8]}"

    respuesta = authenticated_client().post(
        "/settings/taxes",
        data={
            "name": nombre,
            "rate": tasa,
            "tax_type": tipo,
            "applies_to": "both",
            "is_active": "on",
        },
    )

    try:
        assert respuesta.status_code == 302
        with app.app_context():
            impuesto = database.session.execute(database.select(Tax).filter_by(name=nombre)).scalar_one()
            assert impuesto.tax_type == tipo
    finally:
        with app.app_context():
            impuesto = database.session.execute(database.select(Tax).filter_by(name=nombre)).scalar_one_or_none()
            if impuesto is not None:
                database.session.delete(impuesto)
                database.session.commit()


def test_modelo_rechaza_tipo_de_impuesto_desconocido():
    """Asignar o crear un impuesto con un tipo fuera del contrato falla en el ORM."""
    with pytest.raises(ValueError, match="El tipo de impuesto seleccionado no es válido\\."):
        Tax(name="Impuesto inválido", rate=15, tax_type="otro")

    impuesto = Tax(name="Impuesto válido", rate=15, tax_type="percentage")
    with pytest.raises(ValueError, match="El tipo de impuesto seleccionado no es válido\\."):
        impuesto.tax_type = "mystery"


def _crear_plantilla_con_impuesto(*, tipo: str) -> tuple[SalesInvoice, Tax]:
    """Persistir una plantilla mínima de venta y devolver su documento e impuesto."""
    sufijo = uuid4().hex[:8]
    impuesto = Tax(name=f"Impuesto {tipo} {sufijo}", rate=25, tax_type=tipo, applies_to="sales", is_active=True)
    plantilla = TaxTemplate(
        name=f"Plantilla {tipo} {sufijo}",
        company="cacao",
        template_type="selling",
        currency="NIO",
        is_active=True,
    )
    database.session.add_all([impuesto, plantilla])
    database.session.flush()
    documento = SalesInvoice(
        company="cacao",
        document_type="sales_invoice",
        posting_date=date(2026, 12, 3),
        transaction_currency="NIO",
        base_currency="NIO",
        tax_template_id=plantilla.id,
    )
    database.session.add(
        TaxTemplateItem(
            tax_template_id=plantilla.id,
            tax_id=impuesto.id,
            sequence=10,
            calculation_base="net_document",
            behavior="additive",
            is_inclusive=False,
        )
    )
    database.session.flush()
    return documento, impuesto


def test_plantilla_aplica_impuesto_fijo_al_total_documental(app):
    """Un cargo fijo de 25 sobre base neta de 100 produce total de 125."""
    with app.app_context():
        try:
            documento, _impuesto = _crear_plantilla_con_impuesto(tipo="fixed")
            total = calculate_document_total_with_taxes(documento, Decimal("100.00"), [])
            assert total == Decimal("125.0000")
        finally:
            database.session.rollback()


def test_plantilla_rechaza_tipo_heredado_desconocido(app):
    """Un tipo inválido ya persistido no se interpreta como porcentaje por defecto."""
    with app.app_context():
        try:
            documento, impuesto = _crear_plantilla_con_impuesto(tipo="percentage")
            database.session.execute(update(Tax).where(Tax.id == impuesto.id).values(tax_type="other"))
            database.session.expire_all()
            with pytest.raises(ValueError, match="El tipo de impuesto seleccionado no es válido\\."):
                calculate_document_total_with_taxes(documento, Decimal("100.00"), [])
        finally:
            database.session.rollback()
