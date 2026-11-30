# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Baseline dummy de Pre-Alpha; los modelos SQLAlchemy son el esquema.

El esquema funcional se crea exclusivamente con ``create_all`` durante una
inicialización nueva. Esta revisión no crea tablas, columnas, índices ni datos.
Las bases incompatibles se descartan y se recrean; no existe una cadena de
upgrade/downgrade de negocio.
"""

from collections.abc import Sequence

revision = "20260809_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Record the initial SQLAlchemy-created schema as the migration baseline."""


def downgrade() -> None:
    """Remove the baseline marker without dropping application tables."""
