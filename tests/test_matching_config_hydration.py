# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2012: las pantallas de matching hidratan la configuración persistida.

Al seleccionar una compañía con reglas guardadas, compras y ventas deben
prefilar tolerancias, modos y checkboxes en lugar de mostrar los valores por
defecto y sobrescribir la política existente al guardar.
"""

from __future__ import annotations

from decimal import Decimal
from html.parser import HTMLParser
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    ApprovalRequest,
    CompanyDefaultAccount,
    Entity,
    Modules,
    PurchaseMatchingConfig,
    SalesMatchingConfig,
    database,
)

CAMPOS_COMPRAS = (
    "matching_type",
    "price_tolerance_type",
    "price_tolerance_value",
    "qty_tolerance_type",
    "qty_tolerance_value",
)


class _FormSubmissionParser(HTMLParser):
    """Reproduce el orden de controles exitosos que un navegador enviaría."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, list[str]]] = []
        self._current_form: dict[str, list[str]] | None = None
        self._current_select: str | None = None
        self._select_options: list[str] = []
        self._selected_option: str | None = None

    def _append_value(self, name: str | None, value: str) -> None:
        if name and self._current_form is not None:
            self._current_form.setdefault(name, []).append(value)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Collect named controls in browser submission order."""
        attributes = dict(attrs)
        if tag == "form":
            self._current_form = {}
            return
        if self._current_form is None:
            return
        if tag == "input":
            name = attributes.get("name")
            input_type = attributes.get("type", "text")
            if input_type in {"submit", "button", "reset", "image"}:
                return
            if input_type in {"checkbox", "radio"} and "checked" not in attributes:
                return
            default_value = "on" if input_type in {"checkbox", "radio"} else ""
            self._append_value(name, attributes.get("value") or default_value)
        elif tag == "select":
            self._current_select = attributes.get("name")
            self._select_options = []
            self._selected_option = None
        elif tag == "option" and self._current_select:
            value = attributes.get("value", "")
            self._select_options.append(value)
            if "selected" in attributes:
                self._selected_option = value

    def handle_endtag(self, tag: str) -> None:
        """Finish selects and forms as the parser reaches their closing tags."""
        if tag == "select":
            if self._current_select and self._select_options:
                self._append_value(
                    self._current_select,
                    self._selected_option if self._selected_option is not None else self._select_options[0],
                )
            self._current_select = None
            self._select_options = []
            self._selected_option = None
        elif tag == "form" and self._current_form is not None:
            self.forms.append(self._current_form)
            self._current_form = None


def _form_submission(html: str, company: str) -> dict[str, list[str]]:
    """Return the rendered POST form as a browser would submit it."""
    parser = _FormSubmissionParser()
    parser.feed(html)
    forms = [form for form in parser.forms if form.get("config_form") == ["complete"] and form.get("company") == [company]]
    assert len(forms) == 1, "No se encontró de forma única el formulario de matching seleccionado."
    return forms[0]


@pytest.fixture(name="matching_hidratado")
def matching_config_company(app):
    """Compañía aislada con configuración de compras y ventas persistida."""
    sufijo = uuid4().hex[:6]
    company = f"h{sufijo}"
    with app.app_context():
        modulo = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        creado = False
        anterior = False
        if modulo is None:
            modulo = Modules(module="admin", default=False, enabled=True)
            database.session.add(modulo)
            creado = True
        else:
            anterior = modulo.enabled
            modulo.enabled = True
        database.session.add(
            Entity(
                code=company,
                name=f"Compañía {company}",
                company_name=f"Compañía {company} SA",
                tax_id=f"TAX-{company}",
                currency="NIO",
                enabled=True,
                status="activo",
            )
        )
        database.session.flush()
        database.session.add_all(
            [
                PurchaseMatchingConfig(
                    company=company,
                    matching_type="2-way",
                    price_tolerance_type="absolute",
                    price_tolerance_value=Decimal("5"),
                    qty_tolerance_type="absolute",
                    qty_tolerance_value=Decimal("3"),
                    require_purchase_order=False,
                    bridge_account_required=False,
                    auto_reconcile=False,
                    allow_price_difference=True,
                ),
                SalesMatchingConfig(
                    company=company,
                    matching_type="2-way",
                    price_tolerance_type="absolute",
                    price_tolerance_value=Decimal("4.5"),
                    require_sales_order=False,
                    allow_price_difference=True,
                ),
                CompanyDefaultAccount(company=company, apply_advances_automatically=True),
            ]
        )
        database.session.commit()
    yield company
    with app.app_context():
        database.session.execute(database.delete(CompanyDefaultAccount).where(CompanyDefaultAccount.company == company))
        database.session.execute(database.delete(PurchaseMatchingConfig).where(PurchaseMatchingConfig.company == company))
        database.session.execute(database.delete(SalesMatchingConfig).where(SalesMatchingConfig.company == company))
        database.session.execute(database.delete(Entity).where(Entity.code == company))
        modulo = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if modulo is not None:
            if creado:
                database.session.delete(modulo)
            else:
                modulo.enabled = anterior
        database.session.commit()


def test_compras_hidrata_configuracion_existente(authenticated_client, matching_hidratado):
    """El formulario de compras refleja la fila guardada, no los valores por defecto."""
    response = authenticated_client("admin").get(f"/settings/purchase-reconciliation?company={matching_hidratado}")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert "Editar configuración" in cuerpo
    assert "Nueva configuración" not in cuerpo
    form = _form_submission(cuerpo, matching_hidratado)
    assert form["matching_type"] == ["2-way"]
    assert form["price_tolerance_type"] == ["absolute"]
    assert form["qty_tolerance_type"] == ["absolute"]
    assert form["price_tolerance_value"] == ["5.00000000"]
    assert form["qty_tolerance_value"] == ["3.000000000"]
    assert form["require_purchase_order"] == ["_no"]
    assert form["bridge_account_required"] == ["_no"]
    assert form["auto_reconcile"] == ["_no"]
    assert form["allow_price_difference"] == ["on", "_no"]
    assert form["apply_advances_automatically"] == ["on", "_no"]


def test_ventas_hidrata_configuracion_existente(authenticated_client, matching_hidratado):
    """El formulario de ventas refleja la fila guardada, no los valores por defecto."""
    response = authenticated_client("admin").get(f"/settings/sales-matching?company={matching_hidratado}")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert "Editar configuración" in cuerpo
    assert "Nueva configuración" not in cuerpo
    form = _form_submission(cuerpo, matching_hidratado)
    assert form["matching_type"] == ["2-way"]
    assert form["price_tolerance_type"] == ["absolute"]
    assert form["price_tolerance_value"] == ["4.50000000"]
    assert form["require_sales_order"] == ["_no"]
    assert form["allow_price_difference"] == ["on", "_no"]


CAMPOS_COMPRAS_GUARDADOS = CAMPOS_COMPRAS + (
    "require_purchase_order",
    "bridge_account_required",
    "auto_reconcile",
    "allow_price_difference",
)
CAMPOS_VENTAS_GUARDADOS = CAMPOS_COMPRAS[:3] + ("require_sales_order", "allow_price_difference")


def _instantanea(app, modelo, company: str, campos: tuple[str, ...]) -> tuple[str, ...]:
    """Devuelve los valores persistentes relevantes para la comparación."""
    with app.app_context():
        config = database.session.execute(database.select(modelo).filter_by(company=company)).scalar_one()
        valores = tuple(str(getattr(config, campo)) for campo in campos)
        if modelo is PurchaseMatchingConfig:
            adelantos = database.session.execute(
                database.select(CompanyDefaultAccount.apply_advances_automatically).filter_by(company=company)
            ).scalar_one()
            valores += (str(bool(adelantos)),)
        return valores


@pytest.mark.parametrize(
    ("ruta", "modelo", "campos"),
    [
        (
            "/settings/purchase-reconciliation",
            PurchaseMatchingConfig,
            CAMPOS_COMPRAS_GUARDADOS,
        ),
        (
            "/settings/sales-matching",
            SalesMatchingConfig,
            CAMPOS_VENTAS_GUARDADOS,
        ),
    ],
)
# pylint: disable=too-many-arguments,too-many-positional-arguments
def test_post_completo_preserva_la_politica_guardada(app, authenticated_client, matching_hidratado, ruta, modelo, campos):
    """El formulario renderizado republicado no altera la configuración vigente."""
    anterior = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    cliente = authenticated_client("admin")
    try:
        pagina = cliente.get(f"{ruta}?company={matching_hidratado}")
        datos = _form_submission(pagina.get_data(as_text=True), matching_hidratado)
        antes = _instantanea(app, modelo, matching_hidratado, campos)
        respuesta = cliente.post(ruta, data=datos)
        assert respuesta.status_code == 302
        confirmacion = cliente.get(respuesta.headers["Location"])
        assert "guardada correctamente" in confirmacion.get_data(as_text=True)
        assert _instantanea(app, modelo, matching_hidratado, campos) == antes
    finally:
        app.config["MODO_ESCRITORIO"] = anterior


@pytest.mark.parametrize(
    ("ruta", "modelo", "campos"),
    [
        ("/settings/purchase-reconciliation", PurchaseMatchingConfig, CAMPOS_COMPRAS_GUARDADOS),
        ("/settings/sales-matching", SalesMatchingConfig, CAMPOS_VENTAS_GUARDADOS),
    ],
)
# pylint: disable=too-many-arguments,too-many-positional-arguments
def test_post_parcial_se_rechaza_sin_modificar(app, authenticated_client, matching_hidratado, ruta, modelo, campos):
    """Un POST que omite el marcador del formulario no resetea valores de alta."""
    anterior = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    cliente = authenticated_client("admin")
    try:
        antes = _instantanea(app, modelo, matching_hidratado, campos)
        respuesta = cliente.post(
            ruta,
            data={
                "company": matching_hidratado,
                "matching_type": "3-way",
                "price_tolerance_type": "percentage",
            },
        )
        assert respuesta.status_code == 302
        assert _instantanea(app, modelo, matching_hidratado, campos) == antes
        detalle = cliente.get(respuesta.headers["Location"])
        assert "incompleto" in detalle.get_data(as_text=True)
    finally:
        app.config["MODO_ESCRITORIO"] = anterior


CONFIG_COMPLETA = {
    "/settings/purchase-reconciliation": {
        "config_form": "complete",
        "matching_type": "2-way",
        "price_tolerance_type": "absolute",
        "price_tolerance_value": "5.0000",
        "qty_tolerance_type": "absolute",
        "qty_tolerance_value": "3.0000",
        "require_purchase_order": "_no",
        "bridge_account_required": "_no",
        "auto_reconcile": "_no",
        "allow_price_difference": "on",
        "apply_advances_automatically": "on",
    },
    "/settings/sales-matching": {
        "config_form": "complete",
        "matching_type": "2-way",
        "price_tolerance_type": "absolute",
        "price_tolerance_value": "4.5000",
        "require_sales_order": "_no",
        "allow_price_difference": "on",
    },
}


@pytest.mark.parametrize(
    ("ruta", "modelo", "campos", "campo_omitido"),
    [
        (ruta, modelo, campos, campo)
        for ruta, modelo, campos in (
            ("/settings/purchase-reconciliation", PurchaseMatchingConfig, CAMPOS_COMPRAS_GUARDADOS),
            ("/settings/sales-matching", SalesMatchingConfig, CAMPOS_VENTAS_GUARDADOS),
        )
        for campo in CONFIG_COMPLETA[ruta]
    ],
)
# pylint: disable=too-many-arguments,too-many-positional-arguments
def test_post_con_marcador_y_campo_omitido_se_rechaza(
    app, authenticated_client, matching_hidratado, ruta, modelo, campos, campo_omitido
):
    """El marcador del cliente no acredita completitud: el servidor la verifica."""
    cliente = authenticated_client("admin")
    datos = dict(CONFIG_COMPLETA[ruta])
    del datos[campo_omitido]
    datos["company"] = matching_hidratado
    with app.app_context():
        solicitudes_antes = database.session.execute(database.select(ApprovalRequest.id)).scalars().all()
        antes = _instantanea(app, modelo, matching_hidratado, campos)
    respuesta = cliente.post(ruta, data=datos)
    assert respuesta.status_code == 302
    with app.app_context():
        assert _instantanea(app, modelo, matching_hidratado, campos) == antes
        assert database.session.execute(database.select(ApprovalRequest.id)).scalars().all() == solicitudes_antes
    detalle = cliente.get(respuesta.headers["Location"])
    assert "incompleto" in detalle.get_data(as_text=True)
