# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1339: los valores solo se crean para tipos de dimensión activos."""

import re
from uuid import uuid4

import pytest

from cacao_accounting.database import DimensionType, DimensionValue, Modules, database


def _ensure_admin_module(app) -> None:
    """Habilita el módulo que presenta el formulario de dimensiones."""
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if module is None:
            database.session.add(Modules(module="admin", default=False, enabled=True))
        else:
            module.enabled = True
        database.session.commit()


def _dimension_type(app, active: bool) -> str:
    """Crea un tipo aislado para una comprobación de alta de valores."""
    with app.app_context():
        dimension_type = DimensionType(name=f"Dimensión {uuid4().hex[:10]}", is_active=active)
        database.session.add(dimension_type)
        database.session.commit()
        return str(dimension_type.id)


def test_selector_de_valores_solo_ofrece_tipos_activos(app, authenticated_client):
    """El selector omite tipos inactivos y el catálogo los conserva para reactivarlos."""
    _ensure_admin_module(app)
    active_id = _dimension_type(app, True)
    inactive_id = _dimension_type(app, False)
    response = authenticated_client("admin").get("/settings/dimensions")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    selector = re.search(r'<select[^>]*\bid="dimension_type_id"[^>]*>(.*?)</select>', html, flags=re.DOTALL)
    assert selector is not None
    assert active_id in selector.group(1)
    assert inactive_id not in selector.group(1)
    assert inactive_id in html


@pytest.mark.parametrize("kind", ["inactive", "missing"])
def test_add_value_rechaza_tipo_inactivo_o_inexistente(app, authenticated_client, kind):
    """El POST directo no persiste valores huérfanos ni asociados a tipos inactivos."""
    _ensure_admin_module(app)
    dimension_type_id = _dimension_type(app, False) if kind == "inactive" else f"missing-{uuid4().hex}"
    client = authenticated_client("admin")

    response = client.post(
        "/settings/dimensions",
        data={"action": "add_value", "dimension_type_id": dimension_type_id, "value": f"Probe-{uuid4().hex[:8]}"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "El tipo de dimensión seleccionado no es válido." in response.get_data(as_text=True)
    with app.app_context():
        values = (
            database.session.execute(database.select(DimensionValue).filter_by(dimension_type_id=dimension_type_id))
            .scalars()
            .all()
        )
        assert values == []


def test_add_value_persiste_para_tipo_activo(app, authenticated_client):
    """El guard de vigencia conserva la creación para tipos activos."""
    _ensure_admin_module(app)
    dimension_type_id = _dimension_type(app, True)
    value = f"Activo-{uuid4().hex[:8]}"
    response = authenticated_client("admin").post(
        "/settings/dimensions",
        data={"action": "add_value", "dimension_type_id": dimension_type_id, "value": value},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Valor de dimensión agregado correctamente." in response.get_data(as_text=True)
    with app.app_context():
        persisted = database.session.execute(
            database.select(DimensionValue).filter_by(dimension_type_id=dimension_type_id, value=value)
        ).scalar_one()
        assert persisted.is_active is True
