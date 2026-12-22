# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2753: la edición de proyecto rechaza fecha fin anterior al inicio."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad.services import _validate_project_edit_form
from cacao_accounting.database import Project, database


def test_fecha_fin_anterior_al_inicio_se_rechaza(entorno_contable_aislado):
    """La validación del formulario de edición no persiste un rango inválido."""
    app = entorno_contable_aislado.app
    project = Project(
        entity="cacao",
        code=f"P{uuid4().hex[:6].upper()}",
        name="Proyecto fechas",
        enabled=True,
        start=date(2026, 5, 1),
        end=date(2026, 5, 31),
    )
    database.session.add(project)
    database.session.commit()
    formulario = SimpleNamespace(
        inicio=SimpleNamespace(data=date(2026, 5, 20)),
        fin=SimpleNamespace(data=date(2026, 5, 10)),
        capitalizable=SimpleNamespace(data=False),
    )

    with app.test_request_context("/", method="POST", data={"entidad": "cacao"}):
        with pytest.raises(ValueError, match="fecha fin no puede ser anterior"):
            _validate_project_edit_form(formulario, project)
