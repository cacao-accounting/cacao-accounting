# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2002/#2004: la matriz de aprobación distingue el estado y nombra la acción.

Una regla activa y otra inactiva deben renderizar su estado y ofrecer la acción
contraria con un nombre accesible traducible (aria-label/title), no un icono
sin texto.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
from html.parser import HTMLParser
from uuid import uuid4

import pytest

from cacao_accounting.database import ApprovalMatrix, Modules, Roles, database

pytestmark = pytest.mark.skipif(
    os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"},
    reason="La matriz de aprobación no aplica en modo escritorio.",
)


@dataclass
class _ApprovalMatrixRow:
    """Represent one rule row's visible state and toggle labels."""

    text: str = ""
    aria_labels: set[str] = field(default_factory=set)
    titles: set[str] = field(default_factory=set)


class _ApprovalMatrixRows(HTMLParser):
    """Read visible state and accessible toggle labels by rendered table row."""

    def __init__(self):
        super().__init__()
        self.rows: list[_ApprovalMatrixRow] = []
        self._current_row: _ApprovalMatrixRow | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._current_row = _ApprovalMatrixRow()
        elif tag == "button" and self._current_row is not None:
            attributes = dict(attrs)
            if value := attributes.get("aria-label"):
                self._current_row.aria_labels.add(value)
            if value := attributes.get("title"):
                self._current_row.titles.add(value)

    def handle_data(self, data):
        if self._current_row is not None:
            self._current_row.text += f" {data}"

    def handle_endtag(self, tag):
        if tag == "tr" and self._current_row is not None:
            self.rows.append(self._current_row)
            self._current_row = None


@pytest.fixture
def reglas_activas_e_inactivas(app):
    """Habilita admin y crea una regla activa y otra inactiva en cacao."""
    sufijo = uuid4().hex[:6]
    with app.app_context():
        modulo = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if modulo is None:
            modulo = Modules(module="admin", default=False, enabled=True)
            database.session.add(modulo)
            creado = True
        else:
            creado = False
            anterior = modulo.enabled
            modulo.enabled = True
        rol = Roles(name=f"matriz-render-{sufijo}", note=f"Receptor {sufijo}")
        database.session.add(rol)
        database.session.flush()
        tipo = "purchase_order"
        database.session.add_all(
            [
                ApprovalMatrix(
                    company_id="cacao",
                    document_type=tipo,
                    role_id=rol.id,
                    min_amount=Decimal("0"),
                    approval_level=1,
                    enabled=True,
                ),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type=tipo,
                    role_id=rol.id,
                    min_amount=Decimal("0"),
                    approval_level=2,
                    enabled=False,
                ),
            ]
        )
        database.session.commit()
        role_id = rol.id
    yield role_id, sufijo
    with app.app_context():
        database.session.execute(database.delete(ApprovalMatrix).where(ApprovalMatrix.role_id == role_id))
        database.session.execute(database.delete(Roles).where(Roles.id == role_id))
        modulo = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if modulo is not None:
            if creado:
                database.session.delete(modulo)
            else:
                modulo.enabled = anterior
        database.session.commit()


def test_render_muestra_estado_y_accion_accesible(app, authenticated_client, reglas_activas_e_inactivas):
    """Each status row exposes the inverse action to assistive technology."""
    _role_id, sufijo = reglas_activas_e_inactivas

    response = authenticated_client("admin").get("/settings/approval-matrix?company=cacao")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    parser = _ApprovalMatrixRows()
    parser.feed(cuerpo)
    rows = [row for row in parser.rows if f"Receptor {sufijo}" in row.text]
    assert len(rows) == 2
    active_row = next(row for row in rows if re.search(r"\bActiva\b", row.text))
    inactive_row = next(row for row in rows if re.search(r"\bInactiva\b", row.text))
    assert active_row.aria_labels == {"Deshabilitar regla de aprobación"}
    assert active_row.titles == {"Deshabilitar regla de aprobación"}
    assert inactive_row.aria_labels == {"Habilitar regla de aprobación"}
    assert inactive_row.titles == {"Habilitar regla de aprobación"}
