# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Baseline de Pre-Alpha; los modelos SQLAlchemy son el esquema en este punto.

El esquema funcional se crea con ``create_all`` durante una inicialización
nueva. Esta revisión no crea tablas, columnas, índices ni datos. Es el punto
de partida (congelado el 2026-12-12) desde el que encadenan las migraciones
posteriores: toda evolución del esquema de una base con datos requiere una
migración Alembic explícita aprobada según la política de ``AGENTS.md``. Las
bases de desarrollo sin datos reales pueden recrearse; las bases con datos
reales nunca se descartan como mecanismo de actualización.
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
