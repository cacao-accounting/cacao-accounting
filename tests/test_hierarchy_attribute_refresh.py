# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2188: la actualización jerárquica relee los hijos bajo lock."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import Project, Unit, database
from cacao_accounting.database.helpers import update_hierarchy_attributes


def test_actualizacion_jerarquica_relee_hijos_con_lock(app, entorno_contable, monkeypatch):
    """El recorrido posterior no reutiliza una lectura ordinaria de hijos."""
    del entorno_contable
    sufijo = uuid4().hex[:6]
    with app.app_context():
        raiz = Unit(entity="cacao", code=f"RA{sufijo}", name="Raíz", enabled=True)
        database.session.add(raiz)
        database.session.flush()
        update_hierarchy_attributes(raiz)
        hijo = Unit(entity="cacao", code=f"HI{sufijo}", name="Hijo", enabled=True, parent_id=raiz.id)
        database.session.add(hijo)
        database.session.flush()

        capturados: list[object] = []
        original = database.session.execute

        def tracking(statement, *args, **kwargs):
            capturados.append(statement)
            return original(statement, *args, **kwargs)

        monkeypatch.setattr(database.session, "execute", tracking)
        update_hierarchy_attributes(raiz)

        database.session.refresh(hijo)
        assert hijo.level == 1
        assert hijo.path == f"{raiz.path} / Hijo"
        assert any(getattr(statement, "_for_update_arg", None) is not None for statement in capturados)


@pytest.mark.parametrize(("model", "prefix"), [(Unit, "U"), (Project, "P")])
def test_actualizacion_jerarquica_profunda_no_usa_recursion(app, entorno_contable, model, prefix):
    """Una cadena de 1.050 niveles se actualiza sin RecursionError."""
    del entorno_contable
    sufijo = uuid4().hex[:6]
    with app.app_context():
        nodos = []
        parent_id = None
        for indice in range(1050):
            nodo = model(
                id=f"{prefix}{sufijo}{indice:04d}",
                entity="cacao",
                code=f"{prefix}{indice:04d}",
                name=f"N{indice}",
                enabled=True,
                parent_id=parent_id,
            )
            nodos.append(nodo)
            parent_id = nodo.id
        database.session.add_all(nodos)
        database.session.flush()

        update_hierarchy_attributes(nodos[0])

        database.session.refresh(nodos[-1])
        assert nodos[-1].level == 1049
        assert nodos[-1].path.endswith("/ N1049")
