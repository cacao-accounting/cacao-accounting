# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2155: el formulario de filtros por período conserva la búsqueda y el estado.

El macro ``period_list_filters`` (templates/macros.html) debe emitir campos
ocultos con los parámetros ``search`` y ``status`` de la petición para que la
paginación por compañía/período no borre el filtro de texto del listado.
"""

from __future__ import annotations

import re
from uuid import uuid4

import pytest

from cacao_accounting.database import Entity, User, UserCompanyAccess, database

BUSQUEDA = "XQ-TEST"
ESTADO = "draft"


@pytest.fixture
def compania_sin_periodos(app, entorno_contable):
    """Compañía aislada, accesible por admin y sin períodos contables."""
    codigo = f"NP{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Entity(
                code=codigo,
                name=f"Sin períodos {codigo}",
                company_name=f"Sin Períodos {codigo} SA",
                tax_id=codigo,
                currency="NIO",
                enabled=True,
                status="default",
            )
        )
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        database.session.add(UserCompanyAccess(user_id=admin.id, company_code=codigo))
        database.session.commit()
    yield codigo
    with app.app_context():
        database.session.execute(database.delete(UserCompanyAccess).where(UserCompanyAccess.company_code == codigo))
        database.session.execute(database.delete(Entity).where(Entity.code == codigo))
        database.session.commit()


def _bloque_formulario_de_periodo(html: str) -> str:
    """Extrae el formulario de filtros por período del HTML del listado."""
    formularios = re.findall(r"<form\b[^>]*>(.*?)</form>", html, re.DOTALL)
    return next(
        (formulario for formulario in formularios if 'name="accounting_period_from"' in formulario),
        "",
    )


def test_listado_conserva_busqueda_y_estado_en_sus_filtros(app, authenticated_client, entorno_contable):
    """Los filtros visibles y de período conservan búsqueda y estado seleccionados."""
    cliente = authenticated_client()
    respuesta = cliente.get(f"/cash_management/payment/list?search={BUSQUEDA}&status={ESTADO}&company=cacao")

    assert respuesta.status_code == 200
    html = respuesta.get_data(as_text=True)

    formulario = _bloque_formulario_de_periodo(html)
    assert formulario, "El listado con períodos debe renderizar el formulario de filtros por período."
    assert f'<input type="hidden" name="search" value="{BUSQUEDA}">' in formulario
    assert f'<input type="hidden" name="status" value="{ESTADO}">' in formulario
    assert re.search(
        r'<input[^>]*id="list-search"[^>]*value="XQ-TEST"', html, re.DOTALL
    ), "El cuadro de búsqueda debe repetir el término activo."
    assert re.search(r'<option value="draft"[^>]*selected', html), "El estado seleccionado debe quedar marcado."


def test_formulario_de_periodo_no_se_emite_sin_periodos(app, authenticated_client, compania_sin_periodos):
    """Sin períodos para la compañía no hay formulario y por tanto no hay campos ocultos."""
    cliente = authenticated_client()
    respuesta = cliente.get(f"/cash_management/payment/list?search={BUSQUEDA}&company={compania_sin_periodos}")

    assert respuesta.status_code == 200
    html = respuesta.get_data(as_text=True)
    assert _bloque_formulario_de_periodo(html) == ""
    assert '<input type="hidden" name="search"' not in html
