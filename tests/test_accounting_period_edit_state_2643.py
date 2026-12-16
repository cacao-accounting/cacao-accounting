# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2643: editar un período contable no altera su estado almacenado.

El formulario de edición reescribía ``status`` con otra terminología
(``habilitado_abierto``) incluso cuando no se modificaba nada. El estado
canónico vive en ``enabled``/``is_closed``: una edición sin cambios debe
conservar el valor previo y el período debe seguir disponible en el
asistente de cierre mensual.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting.database import AccountingPeriod, FiscalYear, database


@pytest.fixture
def periodo_abierto(app):
    """Período abierto de cacao con año fiscal asociado."""
    sufijo = uuid4().hex[:5]
    with app.app_context():
        anio = FiscalYear(
            entity="cacao",
            name=f"FY-{sufijo}",
            year_start_date=date(2026, 1, 1),
            year_end_date=date(2026, 12, 31),
        )
        database.session.add(anio)
        database.session.flush()
        periodo = AccountingPeriod(
            entity="cacao",
            fiscal_year_id=anio.id,
            name="2026-12",
            status="open",
            enabled=True,
            is_closed=False,
            start=date(2026, 12, 1),
            end=date(2026, 12, 31),
        )
        database.session.add(periodo)
        database.session.commit()
        datos = {"id": periodo.id, "fiscal_year": anio.id, "anio": anio.name, "nombre": periodo.name}
    yield datos
    with app.app_context():
        database.session.execute(database.delete(AccountingPeriod).where(AccountingPeriod.id == datos["id"]))
        database.session.execute(database.delete(FiscalYear).where(FiscalYear.id == datos["fiscal_year"]))
        database.session.commit()


def _editar(cliente, periodo: dict, habilitado: bool = True, **cambios):
    """Envía el formulario de edición como lo haría el navegador."""
    datos = {
        "id": periodo["nombre"],
        "entidad": "cacao",
        "fiscal_year": periodo["fiscal_year"],
        "nombre": periodo["nombre"],
        "inicio": "2026-12-01",
        "fin": "2026-12-31",
        **cambios,
    }
    if habilitado:
        datos["habilitado"] = "y"
    return cliente.post(f"/accounting/accounting_period/{periodo['id']}/edit", data=datos)


def test_editar_sin_cambios_conserva_el_estado(app, authenticated_client, periodo_abierto):
    """Guardar la edición sin cambios no reescribe el estado del período."""
    cliente = authenticated_client("admin")

    response = _editar(cliente, periodo_abierto)

    assert response.status_code == 302
    with app.app_context():
        periodo = database.session.get(AccountingPeriod, periodo_abierto["id"])
        assert periodo.status == "open"
        assert periodo.enabled is True
        assert periodo.is_closed is False


def test_deshabilitar_el_periodo_si_recalcula_el_estado(app, authenticated_client, periodo_abierto):
    """Un cambio real de habilitación mantiene el estado derivado actualizado."""
    cliente = authenticated_client("admin")

    response = _editar(cliente, periodo_abierto, habilitado=False)

    assert response.status_code == 302
    with app.app_context():
        periodo = database.session.get(AccountingPeriod, periodo_abierto["id"])
        assert periodo.enabled is False
        assert periodo.status == "deshabilitado_abierto"


def test_el_periodo_editado_sigue_en_el_selector_del_cierre(app, authenticated_client, periodo_abierto):
    """Tras editar, el selector del cierre mensual sigue ofreciendo el período."""
    cliente = authenticated_client("admin")
    assert _editar(cliente, periodo_abierto).status_code == 302

    response = cliente.get("/api/search-select?doctype=accounting_period_id&company=cacao&is_closed=false&q=2026-12")

    assert response.status_code == 200
    valores = {opcion["value"] for opcion in response.get_json()["results"]}
    assert periodo_abierto["id"] in valores
